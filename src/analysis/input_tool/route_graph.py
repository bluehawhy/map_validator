"""Image-based P/I/E centreline graph and exhaustive simple-route candidates."""
from __future__ import annotations

import logging
import math
import heapq
from collections import defaultdict

import cv2
import numpy as np

from src.core.app_logging import TRACE
from src.analysis.input_tool.blue_palette import blue_color_mask, blue_palette
from src.analysis.input_tool.line_width import measure_line_width
from src.analysis.input_tool.candidate_rgb import component_rgb_diagnostics

APP_LOG = logging.getLogger("map_validator." + __name__.removeprefix("src."))
ROLES = ("P", "I", "E")
MASK_NAMES = {"P": "approach_path", "I": "intersection_path", "E": "guidance"}


def _thin(mask):
    """Zhang-Suen two-pass thinning without an opencv-contrib dependency."""
    p = np.pad(np.uint8(mask != 0), 1)
    while True:
        changed = False
        for step in (0, 1):
            c = p[1:-1,1:-1]
            ns = [p[:-2,1:-1],p[:-2,2:],p[1:-1,2:],p[2:,2:],
                  p[2:,1:-1],p[2:,:-2],p[1:-1,:-2],p[:-2,:-2]]
            count = sum(ns)
            transitions = sum((ns[i] == 0) & (ns[(i+1)%8] == 1) for i in range(8))
            a,b,d,e = ns[0],ns[2],ns[4],ns[6]
            guards = ((a*b*d == 0) & (b*d*e == 0) if step == 0 else
                      (a*b*e == 0) & (a*d*e == 0))
            remove = (c == 1) & (count >= 2) & (count <= 6) & (transitions == 1) & guards
            if remove.any():
                c[remove] = 0
                changed = True
        if not changed:
            return p[1:-1,1:-1]


def _pixel_graph(mask, origin):
    ys,xs = np.nonzero(_thin(mask))
    pixels = set(zip(xs.tolist(),ys.tolist()))
    ox,oy = origin
    adj = {}
    for x,y in sorted(pixels):
        neighbours = []
        for dx,dy in ((-1,0),(1,0),(0,-1),(0,1),(-1,-1),(-1,1),(1,-1),(1,1)):
            q = (x+dx,y+dy)
            if q not in pixels:
                continue
            # Suppress diagonal shortcuts across existing orthogonal corners.
            if dx and dy and ((x+dx,y) in pixels or (x,y+dy) in pixels):
                continue
            neighbours.append(q)
        adj[(x,y)] = sorted(neighbours)
    nodes = {p for p, neighbours in adj.items() if len(neighbours) != 2}
    seen = set()
    for p in adj:
        if p in seen:
            continue
        todo = [p]
        seen.add(p)
        component = []
        while todo:
            q = todo.pop()
            component.append(q)
            for other in adj[q]:
                if other not in seen:
                    seen.add(other)
                    todo.append(other)
        if not any(q in nodes for q in component):
            nodes.add(min(component))
    visited = set()
    chains = []
    for p in sorted(nodes):
        for q in adj[p]:
            if frozenset((p,q)) in visited:
                continue
            chain = [p,q]
            visited.add(frozenset((p,q)))
            while chain[-1] not in nodes:
                prev,curr = chain[-2:]
                other = next(v for v in adj[curr] if v != prev)
                visited.add(frozenset((curr,other)))
                chain.append(other)
            chains.append(chain)
    def absolute(p):
        return [p[0]+ox,p[1]+oy]
    return ({p: {"point":absolute(p),"degree":len(adj[p])} for p in sorted(nodes)},
            [(chain[0],chain[-1],[absolute(p) for p in chain]) for chain in chains])


def _candidate_mask(image, role, group):
    x0,y0,x1,y1 = map(int,group["bbox"])
    h,w = image.shape[:2]
    if not (0 <= x0 < x1 <= w and 0 <= y0 < y1 <= h):
        return None
    ax,ay,bx,by = max(0,x0-3),max(0,y0-3),min(w,x1+3),min(h,y1+3)
    raw = blue_color_mask(image[ay:by,ax:bx],MASK_NAMES[role])
    kernel = int(blue_palette()["closing_kernel_px"])
    closed = cv2.morphologyEx(raw,cv2.MORPH_CLOSE,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(kernel,kernel)))
    mask = closed[y0-ay:y1-ay,x0-ax:x1-ax]
    support = np.zeros((y1-y0,x1-x0),np.uint8)
    contours = [(np.asarray(c,dtype=np.int32).reshape(-1,2)-[x0,y0]).astype(np.int32)
                for c in group.get("contours",[]) if c]
    if not contours:
        return None
    cv2.fillPoly(support,contours,255)
    return cv2.bitwise_and(mask,support),(x0,y0)


def _visible_components(image, role, bounds):
    x0,y0,x1,y1 = bounds
    mask = blue_color_mask(image[y0:y1,x0:x1],MASK_NAMES[role])
    k = int(blue_palette()["closing_kernel_px"])
    mask = cv2.morphologyEx(mask,cv2.MORPH_CLOSE,
                            cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(k,k)))
    _,labels,stats,_ = cv2.connectedComponentsWithStats(mask,connectivity=8)
    return labels,stats,(x0,y0)


def _seed_label(rebuilt, visible):
    mask,(x,y) = rebuilt
    labels,_,(ox,oy) = visible
    h,w = mask.shape
    region = labels[y-oy:y-oy+h,x-ox:x-ox+w]
    if region.shape != mask.shape:
        return None
    vals = region[mask != 0]
    vals = vals[vals > 0]
    if not len(vals):
        return None
    counts = np.bincount(vals)
    label = int(np.argmax(counts))
    return label if counts[label] >= .8*np.count_nonzero(mask) else None


def _extend_seed(rebuilt, visible, label):
    labels,stats,(ox,oy) = visible
    x,y,w,h,_ = map(int,stats[label])
    return np.uint8(labels[y:y+h,x:x+w] == label)*255,(x+ox,y+oy)


def _lane_spine(pixel_nodes, chains):
    """Suppress skeleton cap spurs by retaining the longest endpoint-to-endpoint
    shortest path of each connected lane skeleton. I graphs are never pruned."""
    adj = defaultdict(list)
    for a,b,points in chains:
        if a == b:
            continue
        length = sum(_distance(p,q) for p,q in zip(points,points[1:]))
        adj[a].append((b,length,points))
        adj[b].append((a,length,points[::-1]))
    ends = sorted(p for p in pixel_nodes if len(adj[p]) == 1)
    best = {}
    # Find the geodesic diameter in each connected component; preserve separate
    # components rather than pretending an occlusion has been connected.
    seen = set()
    for root in sorted(pixel_nodes):
        if root in seen:
            continue
        component = {root}
        todo = [root]
        while todo:
            p = todo.pop()
            for q,_,_ in adj[p]:
                if q not in component:
                    component.add(q)
                    todo.append(q)
        seen.update(component)
        terminals = [p for p in ends if p in component]
        if len(terminals) < 2:
            continue
        longest = None
        for start in terminals:
            dist,prev = {start:0.},{}
            queue = [(0.,start)]
            while queue:
                d,p = heapq.heappop(queue)
                if d != dist[p]:
                    continue
                for q,length,points in adj[p]:
                    nd = d+length
                    if nd < dist.get(q,float("inf")):
                        dist[q] = nd
                        prev[q] = (p,points)
                        heapq.heappush(queue,(nd,q))
            for end in terminals:
                if end != start and end in dist and (longest is None or dist[end] > longest[0]):
                    line = []
                    p = end
                    pieces = []
                    while p != start:
                        p,points = prev[p]
                        pieces.append(points)
                    for points in reversed(pieces):
                        line.extend(points if not line else points[1:])
                    longest = (dist[end],start,end,line)
        if longest is not None:
            _,a,b,line = longest
            best[a] = (b,line)
    if not best:
        return pixel_nodes,chains
    out_nodes,out_chains = {},[]
    for a,(b,line) in best.items():
        out_nodes[a] = {**pixel_nodes[a],"degree":1}
        out_nodes[b] = {**pixel_nodes[b],"degree":1}
        out_chains.append((a,b,line))
    return out_nodes,out_chains


def _outward(path, at_start, lookahead=15):
    seq = path if at_start else path[::-1]
    if len(seq) < 2:
        return None
    v = np.asarray(seq[0],dtype=float)-np.asarray(seq[min(lookahead,len(seq)-1)],dtype=float)
    norm = float(np.linalg.norm(v))
    return v/norm if norm else None


def _distance(a,b):
    return math.hypot(a[0]-b[0],a[1]-b[1])


def merge_arrow_occluded_approaches(image, approach, arrows, revision):
    """Group collinear P fragments across one detected arrow, without painting
    any synthetic pixels into the original colour mask or its contours."""
    rules = dict(blue_palette().get("approach_arrow_bridge", {}))
    groups = approach.get("groups", [])
    if len(groups) < 2 or not arrows.get("candidates"):
        return approach
    spines, widths = {}, {}
    rejected = defaultdict(int)
    diagnostics = []

    def reject(reason, **detail):
        rejected[reason] += 1
        entry = {"reason": reason, **detail}
        diagnostics.append(entry)
        APP_LOG.log(TRACE, "[APPROACH_MERGE] revision=%s rejected=%s", revision, entry)

    lookahead = max(15, int(rules.get("tangent_lookahead_px", 45)))
    for i, group in enumerate(groups):
        rebuilt = _candidate_mask(image, "P", group)
        if rebuilt is None:
            reject("missing_component", candidate=group["candidate_id"])
            continue
        nodes, chains = _lane_spine(*_pixel_graph(*rebuilt))
        if len(chains) != 1 or len(nodes) != 2:
            reject("non_single_spine", candidate=group["candidate_id"], chains=len(chains))
            continue
        _, _, line = chains[0]
        width = group.get("width_analysis", {}).get("width_median_px")
        if width is None or len(line) < 8:
            reject("missing_width_or_short_spine", candidate=group["candidate_id"])
            continue
        spines[i] = [(line[0], _outward(line, True, lookahead)),
                     (line[-1], _outward(line, False, lookahead))]
        widths[i] = float(width)
        APP_LOG.debug("[APPROACH_MERGE] revision=%s candidate=%s endpoints=%s width=%s lookahead=%s",
                      revision, group["candidate_id"],
                      [(p, v.round(3).tolist() if v is not None else None) for p,v in spines[i]],
                      width, lookahead)
    proposals = []
    cos_limit = math.cos(math.radians(float(rules.get("max_angle_deg", 20))))
    max_gap = float(rules.get("max_gap_px", 120))
    min_coverage = float(rules.get("min_arrow_coverage", .65))
    for i in sorted(spines):
        for j in sorted(spines):
            if j <= i:
                continue
            wa, wb = widths[i], widths[j]
            pair = {"from_candidate": groups[i]["candidate_id"],
                    "to_candidate": groups[j]["candidate_id"], "width_px": [wa, wb]}
            if abs(wa-wb) > max(float(rules.get("width_delta_px", 3)),
                                max(wa,wb)*float(rules.get("width_delta_fraction", .35))):
                reject("width", **pair)
                continue
            for ia,(pa,va) in enumerate(spines[i]):
                for ib,(pb,vb) in enumerate(spines[j]):
                    gap = _distance(pa,pb)
                    detail = {**pair, "from_point": pa, "to_point": pb, "gap_px": round(gap,3)}
                    if not 0 < gap <= max_gap or va is None or vb is None:
                        reject("distance_or_missing_tangent", **detail)
                        continue
                    delta = (np.asarray(pb,dtype=float)-pa)/gap
                    ca,cb = float(np.dot(va,delta)),float(np.dot(vb,-delta))
                    detail["tangent_cos"] = [round(ca,3), round(cb,3)]
                    if min(ca,cb) < cos_limit:
                        reject("tangent", **detail)
                        continue
                    matched = False
                    samples = np.asarray(pa)+np.linspace(0,1,max(3,math.ceil(gap)+1))[:,None]*(np.asarray(pb)-pa)
                    for arrow in arrows["candidates"]:
                        polygon = np.asarray(arrow.get("polygon", []), dtype=np.float32)
                        if polygon.shape != (4,2):
                            continue
                        margin = float(arrow.get("mask_margin_px",3))
                        coverage = sum(cv2.pointPolygonTest(polygon,tuple(map(float,p)),True) >= -margin
                                       for p in samples)/len(samples)
                        if coverage == 0:
                            continue
                        arrow_detail = {**detail, "arrow_id": arrow["candidate_id"],
                                        "coverage": round(coverage,3)}
                        axis_angle = math.radians(float(arrow["angle_deg"]))
                        axis = np.array([math.cos(axis_angle),math.sin(axis_angle)])
                        axis_cos = abs(float(np.dot(axis,delta)))
                        arrow_detail["arrow_axis_cos"] = round(axis_cos,3)
                        if axis_cos < cos_limit:
                            reject("arrow_axis", **arrow_detail)
                            continue
                        if gap > float(arrow["long_side_px"]) + 2*max(wa,wb)+10:
                            reject("arrow_length", **arrow_detail)
                            continue
                        if coverage < min_coverage:
                            reject("arrow_coverage", **arrow_detail)
                            continue
                        matched = True
                        proposals.append({"a":i,"b":j,"a_end":ia,"b_end":ib,
                            "from_point":pa,"to_point":pb,
                            "arrow_id":arrow["candidate_id"],"gap_px":round(gap,3),
                            "coverage":round(coverage,3),"tangent_cos":[round(ca,3),round(cb,3)],
                            "width_px":[wa,wb]})
                    if not matched:
                        reject("no_eligible_arrow", **detail)
    # Do not guess across ambiguous adjacent lanes: each endpoint must have
    # exactly one eligible opposite endpoint. Multiple arrows on the same
    # pair are collapsed to the strongest support.
    unique = {}
    for p in sorted(proposals,key=lambda p:(-p["coverage"],p["gap_px"],p["arrow_id"])):
        unique.setdefault((p["a"],p["a_end"],p["b"],p["b_end"]),p)
    counts = defaultdict(int)
    for p in unique.values():
        counts[(p["a"],p["a_end"])] += 1
        counts[(p["b"],p["b_end"])] += 1
    parent = list(range(len(groups)))
    def root(i):
        while parent[i] != i:
            i = parent[i]
        return i
    accepted = []
    for p in unique.values():
        a,b = p["a"],p["b"]
        if counts[(a,p["a_end"])] != 1 or counts[(b,p["b_end"])] != 1 or root(a)==root(b):
            reject("ambiguous_or_cycle", proposal=p)
            continue
        parent[root(b)] = root(a)
        accepted.append(p)
    APP_LOG.debug("[APPROACH_MERGE] revision=%s rejected_counts=%s", revision, dict(rejected))
    if not accepted:
        APP_LOG.debug("[APPROACH_MERGE] revision=%s raw=%d proposals=%d accepted=0",revision,len(groups),len(proposals))
        return {**approach,"arrow_merge":{"raw_count":len(groups),"merged_count":len(groups),
                                         "proposals":proposals,"accepted":[],"rules":rules,
                                         "rejected_counts":dict(rejected),"rejected_details":diagnostics}}
    sets = defaultdict(list)
    for i in range(len(groups)):
        sets[root(i)].append(i)
    final = []
    for indices in sorted(sets.values(),key=min):
        original = [groups[i] for i in indices]
        cid = f"P{len(final)+1}"
        bridges = [{**p,"from_member":groups[p["a"]]["candidate_id"],
                    "to_member":groups[p["b"]]["candidate_id"]}
                   for p in accepted if p["a"] in indices and p["b"] in indices]
        group = {**original[0],"candidate_id":cid,"group_id":cid,
                 "member_ids":[g["candidate_id"] for g in original]}
        if bridges:
            boxes = [g["bbox"] for g in original]
            group.update({"bbox":[min(b[0] for b in boxes),min(b[1] for b in boxes),
                                  max(b[2] for b in boxes),max(b[3] for b in boxes)],
                          "contours":[c for g in original for c in g["contours"]],
                          "connected_pixels":sum(g["connected_pixels"] for g in original),
                          "original_color_pixels":sum(g["original_color_pixels"] for g in original),
                          "source_members":original,"arrow_bridges":bridges,
                          "classification_status":"arrow_occlusion_connection_candidate"})
            component,origin = _candidate_mask(image,"P",group)
            ox,oy = origin
            exact = cv2.bitwise_and(component,blue_color_mask(
                image[oy:oy+component.shape[0],ox:ox+component.shape[1]],"approach_path"))
            group["width_analysis"] = measure_line_width(exact,origin)
            group["rgb_analysis"] = component_rgb_diagnostics(image,component,exact,origin,group["color_rgb"])
        final.append(group)
    APP_LOG.debug("[APPROACH_MERGE] revision=%s raw=%d merged=%d accepted=%s",
                 revision,len(groups),len(final),accepted)
    return {**approach,"groups":final,"group_count":len(final),
            "color_counts":{"approach_path":len(final)},
            "raw_groups":groups,"arrow_merge":{"raw_count":len(groups),"merged_count":len(final),
                     "proposals":proposals,"accepted":accepted,"rules":rules,
                     "rejected_counts":dict(rejected),"rejected_details":diagnostics}}


def _route_geometry(route):
    """Measure evidence without counting long shared P/E lanes."""
    orange_length = gap_length = 0.0
    gap_count = 0
    for part in route["parts"]:
        if part["role"] not in ("I", "gap"):
            continue
        length = sum(_distance(a,b) for a,b in zip(part["points"],part["points"][1:]))
        if part["role"] == "I":
            orange_length += length
        else:
            gap_length += length
            gap_count += 1
    return {"orange_length":orange_length,"gap_length":gap_length,"gap_count":gap_count}


def _deduplicate_routes(routes, rules):
    """One public route per P/E pair; keep alternative geometry for audit.

    Different paths to the same exit are not separate route identities.
    Prefer the least inferred distance, then more measured orange line.
    """
    buckets = defaultdict(list)
    for i,route in enumerate(routes,1):
        route["raw_route_id"] = f"{route['approach_id']}-raw{i}"
        key = (route["approach_id"],route["exit_ids"][-1])
        buckets[key].append((route,_route_geometry(route)))
    kept,suppressed = [],[]
    for (pid,eid),candidates in sorted(buckets.items()):
        candidates.sort(key=lambda item:(
            item[1]["gap_length"],-item[1]["orange_length"],item[1]["gap_count"],
            tuple(item[0]["start_point"]),tuple(item[0]["end_point"]),
            tuple(item[0]["intersection_ids"]),item[0]["raw_route_id"]))
        route,geom = candidates[0]
        route["route_id"] = f"{pid}-{eid}"
        route["alternative_count"] = len(candidates)-1
        if len(candidates)>1:
            route["review_flags"] = sorted(set(route["review_flags"]+["same_entry_exit_alternatives_review"]))
        kept.append(route)
        for other,other_geom in candidates[1:]:
            suppressed.append({
                "reason":"same_entry_exit_pair",
                "kept_raw_route_id":route["raw_route_id"],
                "suppressed_raw_route_id":other["raw_route_id"],
                "approach_id":pid,"exit_ids":other["exit_ids"],
                "end_point":other["end_point"],
                "inferred_gap_px":{"kept":round(geom["gap_length"],3),
                                   "suppressed":round(other_geom["gap_length"],3)},
                "observed_orange_px":{"kept":round(geom["orange_length"],3),
                                      "suppressed":round(other_geom["orange_length"],3)},
                "suppressed_route":other,
            })
    return kept,suppressed


def _continues_direction(previous, following, max_angle):
    """Compare travel tangents at a join; actual curved edges remain intact."""
    before = _outward(previous,False)
    after = _outward(following,True)
    if before is None or after is None:
        return True
    return float(np.dot(before,-after)) >= math.cos(math.radians(max_angle))


def analyze_routes(image, approach, intersection, exit_paths, point, revision, *, canvas_bounds=None, road_arrows=None):
    """Enumerate simple paths in phase order; never choose only the nearest exit."""
    rules = dict(blue_palette()["route_linking"])
    max_gap = float(rules["max_gap_px"])
    near = float(rules["near_gap_px"])
    cos_limit = math.cos(math.radians(float(rules["max_gap_angle_deg"])))
    max_states = int(rules["max_states_per_approach"])
    max_routes = int(rules["max_routes_per_approach"])
    nodes,edges = {},{}
    adj,terminals,members = defaultdict(list),defaultdict(list),defaultdict(list)
    issues,links = [],[]
    rejected = defaultdict(int)
    rejected_samples = defaultdict(list)
    widths = {}
    width_samples = {}
    masks = {}
    exact_masks = {}
    outline_cache = {}
    endpoint_lengths = {}
    extension_details = []
    interior_gap = float(rules.get("interior_gap_px", 14))
    branch_gap = float(rules.get("branch_interior_gap_px",22))
    branch_cos = math.cos(math.radians(float(rules.get("branch_min_angle_deg",35))))
    parallel_cos = math.cos(math.radians(float(rules.get("parallel_angle_deg",25))))
    lateral_widths = float(rules.get("parallel_lateral_widths",.8))
    endpoint_width_radius = float(rules.get("endpoint_width_radius_px",20))
    endpoint_width_min_samples = int(rules.get("endpoint_width_min_samples",3))
    endpoint_width_cache = {}
    cap_cache = {}
    outline_gap = float(rules.get("outline_join_gap_px",3))
    outline_center_gap = float(rules.get("outline_join_center_gap_px",20))
    outline_axis_cos = math.cos(math.radians(float(rules.get("outline_join_axis_angle_deg",45))))
    outline_forward_cos = float(rules.get("outline_join_forward_cos",.35))
    green_gap = float(rules.get("green_occlusion_max_gap_px",65))
    green_coverage = float(rules.get("green_occlusion_min_coverage",.65))
    green_min_pixels = int(rules.get("green_occlusion_min_pixels",3))
    green_max_uncovered = int(rules.get("green_occlusion_max_uncovered_px",4))
    green_rgb = np.asarray(rules.get("green_occlusion_rgb",[0,128,0]),dtype=np.uint8)
    short_gap = float(rules.get("short_join_gap_px",8))
    short_cos = float(rules.get("short_join_min_cos",.55))
    strong_cos = float(rules.get("short_join_strong_cos",.94))
    traversal_angle = float(rules.get("max_traversal_turn_deg",105))
    rejected_traversal = defaultdict(int)

    def add_edge(a,b,geometry,role,source,kind="observed_centerline",directed=False):
        eid = len(edges)
        edges[eid] = {"edge_id":eid,"a":a,"b":b,"points":geometry,"role":role,
                      "candidate_id":source,"kind":kind,"directed":directed}
        adj[a].append((eid,b,False))
        if not directed:
            adj[b].append((eid,a,True))
        return eid

    h,w = image.shape[:2]
    bounds = tuple(map(int,canvas_bounds or (0,0,w,h)))
    for role,finding in zip(ROLES,(approach,intersection,exit_paths)):
        groups = finding.get("groups",[])
        rebuilt_groups = {g["candidate_id"]:_candidate_mask(image,role,g) for g in groups}
        visible = (_visible_components(image,role,bounds)
                   if role in ("P","E") and groups and canvas_bounds else None)
        seeds = {cid:_seed_label(item,visible) for cid,item in rebuilt_groups.items()
                 if item is not None and visible is not None}
        seed_counts = defaultdict(int)
        for label in seeds.values():
            if label is not None:
                seed_counts[label] += 1
        for group in groups:
            cid = group["candidate_id"]
            width_analysis = group.get("width_analysis") or {}
            widths[cid] = float(width_analysis.get("width_median_px") or 8.0)
            width_samples[cid] = width_analysis.get("width_samples_px") or []
            rebuilt = rebuilt_groups[cid]
            if rebuilt is None:
                issues.append({"candidate_id":cid,"reason":"missing_component_geometry"})
                continue
            old_mask,old_origin = rebuilt
            label = seeds.get(cid)
            if label is not None and seed_counts[label] == 1 and not group.get("arrow_bridges"):
                extended = _extend_seed(rebuilt,visible,label)
                if np.count_nonzero(extended[0]) >= np.count_nonzero(old_mask):
                    rebuilt = extended
            mask,origin = rebuilt
            masks[cid] = rebuilt
            # The route skeleton may include closing-filled pixels. Contact
            # evidence must use only the original matching RGB pixels.
            ox,oy = origin
            mh,mw = mask.shape
            exact_masks[cid] = (cv2.bitwise_and(mask,blue_color_mask(
                image[oy:oy+mh,ox:ox+mw],MASK_NAMES[role])),origin)
            pixel_nodes,chains = _pixel_graph(mask,origin)
            if role in ("P","E"):
                pixel_nodes,chains = _lane_spine(pixel_nodes,chains)
            if role == "P" and group.get("arrow_bridges"):
                # Reuse the same member skeletons used for endpoint matching.
                # Keep graph keys distinct even if local mask origins coincide.
                pixel_nodes,chains = {},[]
                for i,source in enumerate(group["source_members"]):
                    member_nodes,member_chains = _lane_spine(*_pixel_graph(*_candidate_mask(image,"P",source)))
                    pixel_nodes.update({(i,p):v for p,v in member_nodes.items()})
                    chains.extend(((i,a),(i,b),line) for a,b,line in member_chains)
            detail = {"candidate":cid,"role":role,"roi_bbox":group["bbox"],
                      "route_bbox":[origin[0],origin[1],origin[0]+mask.shape[1],origin[1]+mask.shape[0]],
                      "roi_pixels":int(np.count_nonzero(old_mask)),
                      "route_pixels":int(np.count_nonzero(mask)),
                      "shared_seed":label is not None and seed_counts[label] > 1,
                      "endpoints":[info["point"] for info in pixel_nodes.values() if info["degree"] <= 1]}
            extension_details.append(detail)
            APP_LOG.log(TRACE, "[ROUTE_ANALYSIS] revision=%s component=%s",revision,detail)
            if not pixel_nodes:
                issues.append({"candidate_id":cid,"reason":"empty_centerline"})
                continue
            lookup = {}
            for p,info in pixel_nodes.items():
                nid = len(nodes)
                lookup[p] = nid
                nodes[nid] = {**info,"node_id":nid,"role":role,"candidate_id":cid}
                members[cid].append(nid)
                if info["degree"] <= 1:
                    terminals[role].append(nid)
            for a,b,line in chains:
                if a == b:
                    issues.append({"candidate_id":cid,"reason":"closed_skeleton_cycle","node_id":lookup[a]})
                    continue
                add_edge(lookup[a],lookup[b],line,role,cid)
            if role == "P" and group.get("arrow_bridges"):
                source_index = {g["candidate_id"]:i for i,g in enumerate(group["source_members"])}
                endpoint_lookup = {(p[0],tuple(info["point"])):lookup[p]
                                   for p,info in pixel_nodes.items() if info["degree"] == 1}
                for bridge in group["arrow_bridges"]:
                    a = endpoint_lookup[(source_index[bridge["from_member"]],tuple(bridge["from_point"]))]
                    b = endpoint_lookup[(source_index[bridge["to_member"]],tuple(bridge["to_point"]))]
                    eid = add_edge(a,b,[nodes[a]["point"],nodes[b]["point"]],"gap",None,"inferred_gap")
                    for nid in (a,b):
                        terminals["P"].remove(nid)
                        nodes[nid]["degree"] = 2
                    links.append({"edge_id":eid,"kind":"P_P","attachment":"arrow_occlusion",
                                  "from_candidate":cid,"to_candidate":cid,"from_node":a,"to_node":b,
                                  **bridge})
    outward = {}
    for role in ROLES:
        for nid in terminals[role]:
            if adj[nid]:
                eid,_,rev = adj[nid][0]
                line = edges[eid]["points"]
                lookahead = int(rules.get("approach_tangent_lookahead_px",45)) if role == "P" else 15
                outward[nid] = _outward(line,not rev,lookahead)
                endpoint_lengths[nid] = sum(_distance(p,q) for p,q in zip(line,line[1:]))
    linked_in,linked_out = set(),set()

    def endpoint_width(nid):
        """Reuse original exact-colour medial width samples near this endpoint."""
        if nid not in endpoint_width_cache:
            node = nodes[nid]
            cid = node["candidate_id"]
            point = node["point"]
            values = []
            for sample in width_samples[cid]:
                value = sample.get("width_px")
                position = sample.get("point")
                if (value is not None and position is not None
                        and math.isfinite(value) and value > 0
                        and _distance(point,position) <= endpoint_width_radius):
                    values.append(float(value))
            local = len(values) >= endpoint_width_min_samples
            endpoint_width_cache[nid] = {
                "width_px": float(np.median(values)) if local else widths[cid],
                "global_width_px": widths[cid],
                "sample_count": len(values),
                "source": "endpoint_local_median" if local else "candidate_global_fallback",
            }
        return endpoint_width_cache[nid]

    def cap_pixels(cid, point, radius, tangent=None):
        """Original colour pixels in a bounded endpoint neighbourhood.

        A forward cap excludes the long lateral sides of a parallel lane.
        One pixel behind the skeleton endpoint is allowed for raster rounding.
        """
        mask,(ox,oy) = exact_masks[cid]
        px,py = point
        x0 = max(0,int(math.floor(px-ox-radius)))
        y0 = max(0,int(math.floor(py-oy-radius)))
        x1 = min(mask.shape[1],int(math.ceil(px-ox+radius))+1)
        y1 = min(mask.shape[0],int(math.ceil(py-oy+radius))+1)
        if x1 <= x0 or y1 <= y0:
            return np.empty((0,2),dtype=float)
        ys,xs = np.nonzero(mask[y0:y1,x0:x1])
        pts = np.column_stack((xs+x0+ox,ys+y0+oy)).astype(float)
        delta = pts-np.asarray(point,dtype=float)
        keep = np.sum(delta*delta,axis=1) <= radius*radius
        if tangent is not None:
            keep &= (delta @ tangent) >= -1.5
        return pts[keep]

    def endpoint_cap(nid):
        if nid not in cap_cache:
            node = nodes[nid]
            radius = min(outline_center_gap,max(4.,endpoint_width(nid)["width_px"]*1.25))
            cap_cache[nid] = cap_pixels(node["candidate_id"],node["point"],radius,outward.get(nid))
        return cap_cache[nid]

    def outline_distance(a_pixels,b_pixels):
        """Minimum original pixel-centre separation; 1px/diagonal means contact."""
        if not len(a_pixels) or not len(b_pixels):
            return None
        delta = a_pixels[:,None,:]-b_pixels[None,:,:]
        d2 = np.sum(delta*delta,axis=2)
        i,j = np.unravel_index(int(np.argmin(d2)),d2.shape)
        return {"outline_pixel_distance_px":round(math.sqrt(float(d2[i,j])),3),
                "outline_contact_points":[a_pixels[i].astype(int).tolist(),
                                          b_pixels[j].astype(int).tolist()],
                "outline_pixel_counts":[len(a_pixels),len(b_pixels)]}

    def endpoint_outline_support(a,b,gap,ca,cb):
        va,vb = outward.get(a),outward.get(b)
        if (gap > outline_center_gap or va is None or vb is None or
                ca is None or cb is None):
            return None
        axis = float(np.dot(va,-vb))
        if axis < outline_axis_cos or min(ca,cb) < outline_forward_cos:
            return None
        wa,wb = endpoint_width(a)["width_px"],endpoint_width(b)["width_px"]
        if gap > (wa+wb)/2+outline_gap+2:
            return None
        detail = outline_distance(endpoint_cap(a),endpoint_cap(b))
        if detail is None or detail["outline_pixel_distance_px"] > outline_gap:
            return None
        detail["axis_continuation_cos"] = round(axis,3)
        detail["connection_evidence"] = ("outline_contact" if
            detail["outline_pixel_distance_px"] <= math.sqrt(2)+.001 else "outline_near")
        return detail

    def exact_contains(cid,points):
        mask,(ox,oy) = exact_masks[cid]
        xx,yy = points[:,0]-ox,points[:,1]-oy
        valid = (xx>=0)&(yy>=0)&(xx<mask.shape[1])&(yy<mask.shape[0])
        result = np.zeros(len(points),dtype=bool)
        result[valid] = mask[yy[valid],xx[valid]] != 0
        return result

    def green_occlusion_support(a,b,gap,ca,cb):
        """Green is only evidence for an occluded gap, never a graph edge/candidate."""
        va,vb = outward.get(a),outward.get(b)
        if (not 0 < gap <= green_gap or va is None or vb is None or
                ca is None or cb is None or min(ca,cb) < cos_limit or
                float(np.dot(va,-vb)) < parallel_cos):
            return None
        pa,pb = (np.asarray(nodes[n]["point"],dtype=float) for n in (a,b))
        pts = np.rint(pa+np.linspace(0,1,max(3,math.ceil(gap)+1))[:,None]*(pb-pa)).astype(int)
        # Keep the sequence ordered and remove only consecutive raster duplicates.
        pts = pts[np.r_[True,np.any(np.diff(pts,axis=0)!=0,axis=1)]]
        ca_id,cb_id = (nodes[n]["candidate_id"] for n in (a,b))
        aa,bb = exact_contains(ca_id,pts),exact_contains(cb_id,pts)
        if not aa[0] or not bb[-1]:
            return None
        first = 0
        while first < len(pts) and aa[first]:
            first += 1
        last = len(pts)-1
        while last >= 0 and bb[last]:
            last -= 1
        if first > last:
            return None
        middle = pts[first:last+1]
        if np.any(aa[first:last+1] | bb[first:last+1]):
            return None
        hits = np.all(image[middle[:,1],middle[:,0]] == green_rgb[::-1],axis=1)
        count = int(hits.sum())
        coverage = float(hits.mean())
        longest = run = 0
        for hit in hits:
            run = 0 if hit else run+1
            longest = max(longest,run)
        if count < green_min_pixels or coverage < green_coverage or longest > green_max_uncovered:
            return None
        return {"connection_evidence":"green_occlusion","green_rgb":green_rgb.tolist(),
                "green_samples":count,"gap_samples":len(middle),
                "green_coverage":round(coverage,3),"max_uncovered_samples":longest}

    def reject(kind, reason, a, target, gap, ca=None, cb=None, *, detail=None):
        key = kind+"_"+reason
        rejected[key] += 1
        sample = {"from_candidate":nodes[a]["candidate_id"],
                  "from_point":nodes[a]["point"], "to_candidate":target["candidate_id"],
                  "to_point":target["point"], "gap_px":round(gap,2),
                  "from_tangent_cos":None if ca is None else round(ca,3),
                  "to_tangent_cos":None if cb is None else round(cb,3)}
        if detail is not None:
            sample.update(detail)
        bucket = rejected_samples[key]
        bucket.append(sample)
        bucket.sort(key=lambda item:item["gap_px"])
        del bucket[15:]

    def register(a,b,kind,attachment,ca=None,cb=None):
        na,nb = nodes[a],nodes[b]
        pa,pb = na["point"],nb["point"]
        eid = add_edge(a,b,[pa,pb],"gap",None,"inferred_gap",kind != "I_I")
        links.append({"edge_id":eid,"from_candidate":na["candidate_id"],
                      "to_candidate":nb["candidate_id"],"from_node":a,"to_node":b,
                      "from_point":pa,"to_point":pb,"gap_px":round(_distance(pa,pb),2),
                      "from_tangent_cos":round(ca,3) if ca is not None else None,
                      "to_tangent_cos":round(cb,3) if cb is not None else None,
                      "kind":kind,"attachment":attachment})
        if kind == "P_I":
            linked_out.add(a)
        if kind == "I_E":
            linked_in.add(b)

    def approach_arrow_support(a, b, gap, ca, cb):
        """Extend only P-I joins with observed arrow occlusion in the same lane.
        Do not relax the ordinary distance limit for every pair of lines."""
        if not road_arrows or gap > float(rules.get("approach_arrow_gap_px", 100)):
            return None
        pa,pb = (np.asarray(nodes[n]["point"],dtype=float) for n in (a,b))
        va = outward.get(a)
        if va is None or ca is None or cb is None:
            return None
        width = widths[nodes[a]["candidate_id"]]
        delta = (pb-pa)/gap
        lateral = abs(float(va[0]*(pb-pa)[1]-va[1]*(pb-pa)[0]))
        if (ca < math.cos(math.radians(float(rules.get("approach_arrow_angle_deg",25))))
                or cb < cos_limit
                or lateral > width*float(rules.get("approach_arrow_lateral_widths",2))):
            APP_LOG.log(TRACE, "[ROUTE_ARROW_JOIN] revision=%s rejected=lane_geometry P=%s I=%s gap=%.2f lateral=%.2f tangent=%s",
                          revision,nodes[a]["candidate_id"],nodes[b]["candidate_id"],gap,lateral,[ca,cb])
            return None
        samples = pa+np.linspace(0,1,max(3,math.ceil(gap)+1))[:,None]*(pb-pa)
        evidence = []
        for arrow in road_arrows.get("candidates",[]):
            polygon = np.asarray(arrow.get("polygon",[]),dtype=np.float32)
            if polygon.shape != (4,2):
                continue
            center = polygon.mean(axis=0)-pa
            center_lateral = abs(float(va[0]*center[1]-va[1]*center[0]))
            if center_lateral > width:
                continue
            angle = math.radians(float(arrow["angle_deg"]))
            axis = np.array([math.cos(angle),math.sin(angle)])
            if abs(float(np.dot(axis,va))) < math.cos(math.radians(25)):
                continue
            margin = float(arrow.get("mask_margin_px",3))+width/2
            hits = np.array([cv2.pointPolygonTest(polygon,tuple(map(float,p)),True) >= -margin for p in samples])
            hit_indices = np.flatnonzero(hits)
            covered = float(hits.mean()*gap)
            if (not len(hit_indices) or hit_indices[0]*gap/(len(samples)-1) > width*2
                    or covered < float(rules.get("approach_arrow_min_overlap_px",12))):
                continue
            evidence.append({"arrow_id":arrow["candidate_id"],"arrow_overlap_px":round(covered,2),
                             "lane_lateral_px":round(lateral,2),"arrow_center_lateral_px":round(center_lateral,2)})
        if not evidence:
            APP_LOG.log(TRACE, "[ROUTE_ARROW_JOIN] revision=%s rejected=no_arrow_support P=%s I=%s gap=%.2f",
                          revision,nodes[a]["candidate_id"],nodes[b]["candidate_id"],gap)
            return None
        # Do not skip a nearer orange stroke on the same inferred connection.
        for edge in edges.values():
            if edge["role"] != "I" or edge["candidate_id"] == nodes[b]["candidate_id"]:
                continue
            pts = np.asarray(edge["points"],dtype=float)-pa
            along = pts @ delta
            across = np.abs(pts[:,0]*delta[1]-pts[:,1]*delta[0])
            if np.any((along > width) & (along < gap-width) & (across <= 3)):
                APP_LOG.log(TRACE, "[ROUTE_ARROW_JOIN] revision=%s rejected=intervening_orange P=%s I=%s intervening=%s",
                              revision,nodes[a]["candidate_id"],nodes[b]["candidate_id"],edge["candidate_id"])
                return None
        return max(evidence,key=lambda item:item["arrow_overlap_px"])

    # Only observed orange strokes can establish that another fragment lies
    # between proposed endpoints. Inferred links never supply this evidence.
    observed_orange = [e for e in edges.values() if e["role"] == "I"]

    def intervening_orange(pa,pb,excluded):
        origin = np.asarray(pa,dtype=float)
        vector = np.asarray(pb,dtype=float)-origin
        gap = float(np.linalg.norm(vector))
        if gap <= 2*near:
            return None
        delta = vector/gap
        margin = min(near,gap/4)
        for edge in observed_orange:
            if edge["candidate_id"] in excluded:
                continue
            pts = np.asarray(edge["points"],dtype=float)-origin
            along = pts @ delta
            across = np.abs(pts[:,0]*delta[1]-pts[:,1]*delta[0])
            if np.any((along > margin) & (along < gap-margin) & (across <= 3)):
                return edge["candidate_id"]
        return None

    def connect(a,b,kind):
        na,nb = nodes[a],nodes[b]
        if na["candidate_id"] == nb["candidate_id"]:
            return
        pa,pb = na["point"],nb["point"]
        gap = _distance(pa,pb)
        limit = float(rules.get("exit_gap_px",55)) if kind == "I_E" else max_gap
        va,vb = outward.get(a),outward.get(b)
        ca=cb=None
        if gap:
            delta = (np.asarray(pb,dtype=float)-pa)/gap
            ca = float(np.dot(va,delta)) if va is not None else None
            cb = float(np.dot(vb,-delta)) if vb is not None else None
        # Prefer measured cap contact, then actual green occlusion; ordinary
        # centreline geometry remains the fallback when evidence is absent.
        evidence = endpoint_outline_support(a,b,gap,ca,cb)
        if evidence is None:
            evidence = green_occlusion_support(a,b,gap,ca,cb)
        if gap > limit and not (evidence and evidence["connection_evidence"] == "green_occlusion"):
            support = approach_arrow_support(a,b,gap,ca,cb) if kind == "P_I" else None
            if support is None:
                reject(kind,"distance",a,nb,gap,ca,cb)
                return
            register(a,b,kind,"approach_arrow_occlusion_review",ca,cb)
            links[-1].update(support)
            APP_LOG.debug("[ROUTE_ARROW_JOIN] revision=%s accepted=%s",revision,links[-1])
            return
        # Endpoint continuations must point towards one another. A short
        # skeleton cap may have a noisy tangent, but must still face forward.
        short_orange = (kind == "I_E" and endpoint_lengths.get(a,0) < 5
                        and cb is not None and cb >= cos_limit
                        and (ca is None or ca >= 0))
        short_join = (0 < gap <= short_gap and ca is not None and cb is not None
                      and min(ca,cb) >= short_cos and max(ca,cb) >= strong_cos)
        if gap and not (evidence or short_orange or short_join or
                        (ca is not None and cb is not None and min(ca,cb) >= cos_limit)):
            reject(kind,"tangent",a,nb,gap,ca,cb)
            return
        # Parallel lane ends can be close and face the same direction but
        # must not shift across a full lane. Use local endpoint width rather
        # than a median biased by thin pixels far from this join.
        width_detail = None
        if gap and va is not None and vb is not None and abs(float(np.dot(va,vb))) >= parallel_cos:
            lateral = max(abs(float(va[0]*(pb[1]-pa[1])-va[1]*(pb[0]-pa[0]))),
                          abs(float(vb[0]*(pb[1]-pa[1])-vb[1]*(pb[0]-pa[0]))))
            wa,wb = endpoint_width(a),endpoint_width(b)
            lateral_limit = min(wa["width_px"],wb["width_px"])*lateral_widths
            width_detail = {
                "endpoint_widths": [wa,wb],
                "lateral_offset_px": round(lateral,3),
                "lateral_limit_px": round(lateral_limit,3),
                "endpoint_width_radius_px": endpoint_width_radius,
            }
            if lateral > lateral_limit:
                reject(kind,"parallel_lane_offset",a,nb,gap,ca,cb,
                       detail={**(evidence or {}),**width_detail})
                APP_LOG.log(TRACE,"[ROUTE_WIDTH_JOIN] revision=%s rejected %s -> %s detail=%s",
                            revision,na["candidate_id"],nb["candidate_id"],width_detail)
                return
        skipped = intervening_orange(pa,pb,{na["candidate_id"],nb["candidate_id"]})
        if skipped is not None:
            reject(kind,"intervening_orange",a,nb,gap,ca,cb)
            APP_LOG.log(TRACE,"[ROUTE_ANALYSIS] rejected bypass %s -> %s via %s",
                        na["candidate_id"],nb["candidate_id"],skipped)
            return
        register(a,b,kind,evidence["connection_evidence"]+"_review" if evidence
                 else "short_orange_tangent_review" if short_orange
                 else "short_endpoint_review" if short_join and min(ca,cb)<cos_limit
                 else "endpoint_to_endpoint",ca,cb)
        if evidence is not None:
            links[-1].update(evidence)
            APP_LOG.log(TRACE,"[ROUTE_REGION_JOIN] revision=%s accepted %s -> %s evidence=%s",
                        revision,na["candidate_id"],nb["candidate_id"],evidence)
        if width_detail is not None:
            links[-1].update(width_detail)
            APP_LOG.log(TRACE,"[ROUTE_WIDTH_JOIN] revision=%s accepted %s -> %s detail=%s",
                        revision,na["candidate_id"],nb["candidate_id"],width_detail)

    for a in terminals["P"]:
        for b in terminals["I"]:
            connect(a,b,"P_I")
    for i,a in enumerate(terminals["I"]):
        for b in terminals["I"][i+1:]:
            connect(a,b,"I_I")
        for b in terminals["E"]:
            connect(a,b,"I_E")

    # A short branch can end against the middle of a long orange stroke.
    # Examine every distinct orange edge, not just its endpoints. Insert a
    # real graph vertex at the attachment before traversing any paths.
    proposals = defaultdict(list)
    endpoint_pairs = set()
    for link in links:
        a,b = link["from_node"],link["to_node"]
        endpoint_pairs.add((a,nodes[b]["candidate_id"]))
        endpoint_pairs.add((b,nodes[a]["candidate_id"]))
    for role in ROLES:
        for nid in terminals[role]:
            node = nodes[nid]
            origin = np.asarray(node["point"],dtype=float)
            tangent = outward.get(nid)
            for edge in observed_orange:
                cid = edge["candidate_id"]
                if cid == node["candidate_id"] or (nid,cid) in endpoint_pairs:
                    continue
                pts = np.asarray(edge["points"],dtype=float)
                # Avoid reattaching to the immediate neighbourhood of an
                # existing endpoint, which would create duplicate tiny loops.
                if len(pts) < 13:
                    continue
                distances = np.linalg.norm(pts-origin,axis=1)
                idx = int(np.argmin(distances[5:-5]))+5
                gap = float(distances[idx])
                kind = {"P":"P_I","I":"I_I","E":"I_E"}[role]
                target = {"candidate_id":cid,"point":edge["points"][idx]}
                # Extend only orange-to-orange branch attachments, never
                # increase the general P/E interior join tolerance.
                limit = branch_gap if kind == "I_I" else interior_gap
                if gap > limit:
                    reject(kind,"interior_distance",nid,target,gap)
                    continue
                if idx == 5 or idx == len(pts)-6:
                    # A minimum on the clipped boundary is usually an
                    # endpoint match, not an interior attachment.
                    if distances[idx] > min(distances[0],distances[-1]):
                        continue
                cosine = (float(np.dot(tangent,(pts[idx]-origin)/gap))
                          if tangent is not None and gap else None)
                evidence = None
                if (gap <= outline_center_gap and cosine is not None and
                        cosine >= outline_forward_cos):
                    radius = min(outline_center_gap,max(4.,widths[cid]*1.25))
                    detail = outline_distance(endpoint_cap(nid),cap_pixels(cid,target["point"],radius))
                    if detail is not None and detail["outline_pixel_distance_px"] <= outline_gap:
                        evidence = {**detail,"connection_evidence":"outline_interior"}
                if gap and (cosine is None or (cosine < cos_limit and evidence is None)):
                    reject(kind,"interior_tangent",nid,target,gap,cosine)
                    continue
                # A branch must approach the receiving orange stroke at an
                # actual angle, not simply lie alongside a parallel lane.
                span = min(10,idx,len(pts)-1-idx)
                target_axis = pts[idx+span]-pts[idx-span]
                axis_length = float(np.linalg.norm(target_axis))
                if (not axis_length or tangent is None or
                        abs(float(np.dot(tangent,target_axis/axis_length))) > branch_cos):
                    reject(kind,"interior_parallel",nid,target,gap,cosine)
                    continue
                if intervening_orange(node["point"],target["point"],{cid,node["candidate_id"]}):
                    reject(kind,"interior_intervening_orange",nid,target,gap,cosine)
                    continue
                proposals[edge["edge_id"]].append((idx,nid,kind,cosine,evidence))

    for eid,attachments in sorted(proposals.items()):
        edge = edges[eid]
        a,b = edge["a"],edge["b"]
        adj[a] = [item for item in adj[a] if item[0] != eid]
        adj[b] = [item for item in adj[b] if item[0] != eid]
        edge["superseded"] = True
        split = {}
        for idx,_,_,_,_ in attachments:
            if idx not in split:
                node_id = len(nodes)
                split[idx] = node_id
                nodes[node_id] = {"node_id":node_id,"point":edge["points"][idx],
                                  "degree":3,"role":"I","candidate_id":edge["candidate_id"],
                                  "inferred_attachment":True}
        prev_idx,prev_node = 0,a
        for idx,node_id in sorted(split.items()):
            add_edge(prev_node,node_id,edge["points"][prev_idx:idx+1],"I",edge["candidate_id"])
            prev_idx,prev_node = idx,node_id
        add_edge(prev_node,b,edge["points"][prev_idx:],"I",edge["candidate_id"])
        for idx,nid,kind,cosine,evidence in attachments:
            target = split[idx]
            if kind == "I_E":
                register(target,nid,kind,"endpoint_to_interior",None,cosine)
            else:
                register(nid,target,kind,"endpoint_to_interior",cosine,None)
            if evidence is not None:
                links[-1].update(evidence)
                APP_LOG.log(TRACE,"[ROUTE_REGION_JOIN] revision=%s accepted interior evidence=%s",revision,links[-1])

    def route_outlines(parts):
        # Assign pixels of a branched I component to the selected graph
        # segments, rather than drawing a stroke around every skeleton edge.
        chosen = defaultdict(set)
        for part in parts:
            if part["role"] in ROLES:
                chosen[part["candidate_id"]].add(part["edge_id"])
        polygons = []
        for cid,ids in chosen.items():
            cache_key = (cid,tuple(sorted(ids)))
            if cache_key not in outline_cache:
                mask,(ox,oy) = masks[cid]
                remaining = [e for e in edges.values()
                             if e["candidate_id"] == cid and not e.get("superseded")
                             and e["edge_id"] not in ids]
                selected = mask
                if cid.startswith("I") and remaining:
                    def raster(lines):
                        seed = np.zeros(mask.shape,np.uint8)
                        for line in lines:
                            pts = (np.asarray(line,dtype=np.int32)-[ox,oy]).astype(np.int32)
                            cv2.polylines(seed,[pts],False,255,1)
                        return cv2.distanceTransform(255-seed,cv2.DIST_L2,5)
                    yes = raster([edges[eid]["points"] for eid in ids])
                    no = raster([e["points"] for e in remaining])
                    selected = np.uint8((mask != 0) & (yes <= no+.5))*255
                contours,_ = cv2.findContours(selected,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
                outline_cache[cache_key] = [
                    (cv2.approxPolyDP(c,.65,True).reshape(-1,2)+[ox,oy]).tolist()
                    for c in contours if cv2.contourArea(c) >= 1
                ]
            polygons.extend(outline_cache[cache_key])
        return polygons

    for role in ROLES:
        APP_LOG.log(TRACE, "[ROUTE_ANALYSIS] revision=%s role=%s endpoints=%s",
                     revision,role,[{"node":nid,"candidate":nodes[nid]["candidate_id"],
                                     "point":nodes[nid]["point"],
                                     "outward":outward[nid].round(3).tolist()
                                     if outward.get(nid) is not None else None}
                                    for nid in terminals[role]])
    for key,samples in sorted(rejected_samples.items()):
        APP_LOG.log(TRACE, "[ROUTE_ANALYSIS] revision=%s rejected_kind=%s count=%s closest=%s",
                     revision,key,rejected[key],samples[:5])
    APP_LOG.debug("[ROUTE_ANALYSIS] revision=%s graph_nodes=%d edges=%d terminals=%s links=%d rejected=%s rules=%s",
                 revision,len(nodes),len(edges),{k:len(terminals[k]) for k in ROLES},
                 len(links),dict(rejected),rules)
    for link in links:
        APP_LOG.log(TRACE, "[ROUTE_ANALYSIS] revision=%s link=%s",revision,link)

    all_routes,all_incomplete,approach_results = [],[],[]
    all_duplicates = []
    for group in approach.get("groups",[]):
        pid = group["candidate_id"]
        own = members.get(pid,[])
        ends = [nid for nid in own if nodes[nid]["degree"] <= 1]
        starts = [nid for nid in ends if nid not in linked_out]
        start_reason = "opposite_linked_intersection_endpoint"
        if not any(nid in linked_out for nid in ends):
            # The red marker is a position, not a travel direction. Prefer the
            # end farther from observed intersection geometry for incomplete P.
            targets = [nodes[n]["point"] for n in terminals["I"]]
            if starts and targets:
                starts = [max(starts,key=lambda nid:min(_distance(nodes[nid]["point"],p) for p in targets))]
                start_reason = "farther_from_intersection"
            else:
                start_reason = "direction_unknown_keep_endpoints"
        if not starts:
            starts = ends or own[:1]
            start_reason = "ambiguous_linked_endpoints"
        APP_LOG.debug("[ROUTE_ANALYSIS] revision=%s approach=%s start_reason=%s starts=%s linked_ends=%s",
                      revision,pid,start_reason,[nodes[n]["point"] for n in starts],
                      [nodes[n]["point"] for n in ends if n in linked_out])
        routes,incomplete,signatures = [],[],set()
        incomplete_count = 0
        states = 0
        stack = [(nid,(),frozenset((nid,)),()) for nid in reversed(starts)]
        truncated = False

        def save(nid,trail,why,flags):
            nonlocal incomplete_count
            parts = []
            ids = {role:[] for role in ROLES}
            for eid,rev in trail:
                edge = edges[eid]
                role,cid = edge["role"],edge["candidate_id"]
                coords = edge["points"][::-1] if rev else edge["points"]
                parts.append({"role":role,"candidate_id":cid,"kind":edge["kind"],
                              "edge_id":eid,"points":coords,"width_px":widths.get(cid,8.0)})
                if role in ids and cid not in ids[role]:
                    ids[role].append(cid)
            signature = tuple(trail) if trail else ("isolated",nid)
            if signature in signatures:
                return
            signatures.add(signature)
            terminal = nodes[nid]
            complete = (why == "exit_endpoint" and bool(ids["P"]) and
                        bool(ids["I"]) and bool(ids["E"]))
            entry = {"approach_id":pid,"intersection_ids":ids["I"],
                           "exit_ids":ids["E"],"status":"connected_candidate" if complete else "incomplete",
                           "reason":why,"review_flags":sorted(set(flags)),
                           "parts":parts,"end_point":terminal["point"],
                           "outline_polygons":route_outlines(parts),
                           "entered_exit_candidate":terminal["candidate_id"] if terminal["role"] == "E" else None,
                           "exit_terminal_reached":complete,
                           "start_point":parts[0]["points"][0] if parts else terminal["point"]}
            if complete:
                routes.append(entry)
            else:
                incomplete_count += 1
                if len(incomplete) < max_routes:
                    incomplete.append(entry)

        while stack:
            if states >= max_states or len(routes) >= max_routes:
                truncated = True
                break
            nid,trail,visited,flags = stack.pop()
            states += 1
            node = nodes[nid]
            if node["degree"] >= 3:
                flags = (*flags,"junction_or_crossing_review")
            if len(starts) > 1:
                flags = (*flags,"multiple_start_endpoints")
            if (node["role"] == "E" and node["degree"] <= 1 and trail
                    and edges[trail[-1][0]]["role"] == "E"):
                save(nid,trail,"exit_endpoint",flags)
                continue
            possible = [(eid,other,rev) for eid,other,rev in adj[nid]
                        if other not in visited and
                        (node["role"] != "E" or
                         (edges[eid]["role"] == "E" and edges[eid]["candidate_id"] == node["candidate_id"]))]
            if trail:
                prev_eid,prev_rev = trail[-1]
                previous = edges[prev_eid]
                before = previous["points"][::-1] if prev_rev else previous["points"]
                filtered = []
                for eid,other,rev in possible:
                    edge = edges[eid]
                    # Two inferred links in succession skip the observed line
                    # between them, manufacturing routes through a single node.
                    if previous["kind"] == edge["kind"] == "inferred_gap":
                        rejected_traversal["consecutive_inferred_gaps"] += 1
                        continue
                    after = edge["points"][::-1] if rev else edge["points"]
                    if not _continues_direction(before,after,traversal_angle):
                        rejected_traversal["reverse_direction"] += 1
                        continue
                    filtered.append((eid,other,rev))
                possible = filtered
            if not possible:
                save(nid,trail,"no_next_edge_inside_exit" if node["role"] == "E"
                     else "no_further_connection",flags)
                continue
            for eid,other,rev in reversed(possible):
                edge = edges[eid]
                more = (*flags,"inferred_gap_review") if edge["kind"] == "inferred_gap" else flags
                stack.append((other,(*trail,(eid,rev)),visited|{other},more))
        raw_connected_count = len(routes)
        routes,duplicates = _deduplicate_routes(routes,rules)
        routes.sort(key=lambda r:(r["end_point"],r["raw_route_id"]))
        for r in routes:
            # Identity was assigned once per pair by _deduplicate_routes.
            # Never append an internal branch suffix to a completed route.
            if truncated:
                r["review_flags"] = sorted(set(r["review_flags"]+["search_truncated"]))
            APP_LOG.debug("[ROUTE_ANALYSIS] revision=%s route=%s status=%s P=%s I=%s E=%s exit_terminal_reached=%s end=%s reason=%s flags=%s",
                         revision,r["route_id"],r["status"],pid,r["intersection_ids"],
                         r["exit_ids"],r["exit_terminal_reached"],r["end_point"],r["reason"],r["review_flags"])
        retained_ids = {r["raw_route_id"]:r["route_id"] for r in routes}
        for duplicate in duplicates:
            duplicate["kept_route_id"] = retained_ids[duplicate["kept_raw_route_id"]]
            APP_LOG.debug("[ROUTE_ANALYSIS] revision=%s duplicate_suppressed=%s",
                         revision,{k:v for k,v in duplicate.items() if k != "suppressed_route"})
        all_duplicates.extend(duplicates)
        APP_LOG.debug("[ROUTE_ANALYSIS] revision=%s dedup_approach=%s raw_connected=%d retained=%d suppressed=%d",
                     revision,pid,raw_connected_count,len(routes),len(duplicates))
        count = len(routes)
        for i,r in enumerate(incomplete,1):
            r["route_id"] = f"{pid}-Q{i}"
            APP_LOG.debug("[ROUTE_ANALYSIS] revision=%s incomplete=%s end=%s I=%s E=%s reason=%s flags=%s",
                         revision,r["route_id"],r["end_point"],r["intersection_ids"],r["exit_ids"],r["reason"],r["review_flags"])
        all_incomplete.extend(incomplete)
        approach_results.append({"approach_id":pid,"start_nodes":starts,"start_reason":start_reason,
                                 "route_count":len(routes),"connected_count":count,
                                 "raw_connected_count":raw_connected_count,"duplicate_count":len(duplicates),
                                 "incomplete_count":incomplete_count,"incomplete_retained":len(incomplete),"states":states,
                                 "search_truncated":truncated,
                                 "status":"search_truncated" if truncated else "candidate" if routes else "incomplete" if incomplete_count else "no_centerline"})
        all_routes.extend(routes)
        APP_LOG.debug("[ROUTE_ANALYSIS] revision=%s approach_summary=%s",revision,approach_results[-1])
    APP_LOG.debug("[ROUTE_ANALYSIS] revision=%s rejected_traversal=%s",revision,dict(rejected_traversal))
    APP_LOG.debug("[ROUTE_ANALYSIS] revision=%s geometry_issues=%s",revision,issues)
    truncated_count = sum(bool(a["search_truncated"]) for a in approach_results)
    APP_LOG.info("[ROUTE_ANALYSIS] revision=%s approaches=%d connected=%d incomplete=%d duplicates=%d",
                 revision,len(approach_results),len(all_routes),
                 sum(a["incomplete_count"] for a in approach_results),len(all_duplicates))
    if truncated_count or issues:
        APP_LOG.warning("[ROUTE_ANALYSIS] revision=%s truncated_approaches=%d geometry_issues=%d",
                        revision,truncated_count,len(issues))
    return {"method":"region_supported_unique_entry_exit_v8","rules":rules,
            "status":"candidate_needs_review" if all_routes else "insufficient_evidence",
            "route_count":len(all_routes),
            "connected_count":sum(r["status"]=="connected_candidate" for r in all_routes),
            "search_truncated":any(a["search_truncated"] for a in approach_results),
            "approaches":approach_results,"routes":all_routes,"links":links,
            "raw_connected_count":sum(a["raw_connected_count"] for a in approach_results),
            "duplicate_count":len(all_duplicates),"duplicate_routes":all_duplicates,
            "incomplete_routes":all_incomplete,
            "incomplete_count":sum(a["incomplete_count"] for a in approach_results),
            "graph":{"nodes":list(nodes.values()),"edges":[e for e in edges.values() if not e.get("superseded")]},
            "rejected_link_counts":dict(rejected),"rejected_link_samples":dict(rejected_samples),
            "rejected_traversal_counts":dict(rejected_traversal),
            "geometry_issues":issues,"component_extensions":extension_details,
            "limitations":["2d_crossings_not_proven_connections","interior_links_are_hypotheses",
                           "orange_candidate_roi_limits","visible_extent_only","p_e_spine_longest_geodesic","p_fragments_bridged_only_at_detected_arrows","extended_p_i_joins_require_occlusion_evidence","other_p_e_gaps_not_bridged","same_entry_exit_representative_is_heuristic","branch_interior_geometry_requires_review","outline_and_green_occlusion_connections_require_review"]}
