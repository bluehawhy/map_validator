"""Image-based P/I/E centreline graph and exhaustive simple-route candidates."""
from __future__ import annotations

import logging
import math
from collections import defaultdict

import cv2
import numpy as np

from .blue_palette import blue_color_mask, blue_palette

APP_LOG = logging.getLogger(__name__)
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
    closed = cv2.morphologyEx(raw,cv2.MORPH_CLOSE,np.ones((kernel,kernel),np.uint8))
    mask = closed[y0-ay:y1-ay,x0-ax:x1-ax]
    support = np.zeros((y1-y0,x1-x0),np.uint8)
    contours = [(np.asarray(c,dtype=np.int32).reshape(-1,2)-[x0,y0]).astype(np.int32)
                for c in group.get("contours",[]) if c]
    if not contours:
        return None
    cv2.fillPoly(support,contours,255)
    return cv2.bitwise_and(mask,support),(x0,y0)


def _outward(path, at_start):
    seq = path if at_start else path[::-1]
    if len(seq) < 2:
        return None
    v = np.asarray(seq[0],dtype=float)-np.asarray(seq[min(8,len(seq)-1)],dtype=float)
    norm = float(np.linalg.norm(v))
    return v/norm if norm else None


def _distance(a,b):
    return math.hypot(a[0]-b[0],a[1]-b[1])


def analyze_routes(image, approach, intersection, exit_paths, point, revision):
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
    interior_gap = float(rules.get("interior_gap_px", 14))

    def add_edge(a,b,geometry,role,source,kind="observed_centerline",directed=False):
        eid = len(edges)
        edges[eid] = {"edge_id":eid,"a":a,"b":b,"points":geometry,"role":role,
                      "candidate_id":source,"kind":kind,"directed":directed}
        adj[a].append((eid,b,False))
        if not directed:
            adj[b].append((eid,a,True))
        return eid

    for role,finding in zip(ROLES,(approach,intersection,exit_paths)):
        for group in finding.get("groups",[]):
            cid = group["candidate_id"]
            widths[cid] = float((group.get("width_analysis") or {}).get("width_median_px") or 8.0)
            rebuilt = _candidate_mask(image,role,group)
            if rebuilt is None:
                issues.append({"candidate_id":cid,"reason":"missing_component_geometry"})
                continue
            mask,origin = rebuilt
            pixel_nodes,chains = _pixel_graph(mask,origin)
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
    outward = {}
    for role in ROLES:
        for nid in terminals[role]:
            if adj[nid]:
                eid,_,rev = adj[nid][0]
                outward[nid] = _outward(edges[eid]["points"],not rev)
    linked_in,linked_out = set(),set()

    def reject(kind, reason, a, target, gap, ca=None, cb=None):
        key = kind+"_"+reason
        rejected[key] += 1
        sample = {"from_candidate":nodes[a]["candidate_id"],
                  "from_point":nodes[a]["point"], "to_candidate":target["candidate_id"],
                  "to_point":target["point"], "gap_px":round(gap,2),
                  "from_tangent_cos":None if ca is None else round(ca,3),
                  "to_tangent_cos":None if cb is None else round(cb,3)}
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

    def connect(a,b,kind):
        na,nb = nodes[a],nodes[b]
        if na["candidate_id"] == nb["candidate_id"]:
            return
        pa,pb = na["point"],nb["point"]
        gap = _distance(pa,pb)
        if gap > max_gap:
            reject(kind,"distance",a,nb,gap)
            return
        va,vb = outward.get(a),outward.get(b)
        ca=cb=None
        if gap:
            delta = (np.asarray(pb,dtype=float)-pa)/gap
            ca = float(np.dot(va,delta)) if va is not None else None
            cb = float(np.dot(vb,-delta)) if vb is not None else None
        if gap > near and (ca is None or cb is None or ca < cos_limit or cb < cos_limit):
            reject(kind,"tangent",a,nb,gap,ca,cb)
            return
        register(a,b,kind,"endpoint_to_endpoint",ca,cb)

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
    observed_orange = [e for e in edges.values() if e["role"] == "I"]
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
                if gap > interior_gap:
                    reject(kind,"interior_distance",nid,target,gap)
                    continue
                if idx == 5 or idx == len(pts)-6:
                    # A minimum on the clipped boundary is usually an
                    # endpoint match, not an interior attachment.
                    if distances[idx] > min(distances[0],distances[-1]):
                        continue
                cosine = (float(np.dot(tangent,(pts[idx]-origin)/gap))
                          if tangent is not None and gap else None)
                if gap > near and (cosine is None or cosine < cos_limit):
                    reject(kind,"interior_tangent",nid,target,gap,cosine)
                    continue
                proposals[edge["edge_id"]].append((idx,nid,kind,cosine))

    for eid,attachments in sorted(proposals.items()):
        edge = edges[eid]
        a,b = edge["a"],edge["b"]
        adj[a] = [item for item in adj[a] if item[0] != eid]
        adj[b] = [item for item in adj[b] if item[0] != eid]
        edge["superseded"] = True
        split = {}
        for idx,_,_,_ in attachments:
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
        for idx,nid,kind,cosine in attachments:
            target = split[idx]
            if kind == "I_E":
                register(target,nid,kind,"endpoint_to_interior",None,cosine)
            else:
                register(nid,target,kind,"endpoint_to_interior",cosine,None)

    for role in ROLES:
        APP_LOG.info("[ROUTE_ANALYSIS] revision=%s role=%s endpoints=%s",
                     revision,role,[{"node":nid,"candidate":nodes[nid]["candidate_id"],
                                     "point":nodes[nid]["point"],
                                     "outward":outward[nid].round(3).tolist()
                                     if outward.get(nid) is not None else None}
                                    for nid in terminals[role]])
    for key,samples in sorted(rejected_samples.items()):
        APP_LOG.info("[ROUTE_ANALYSIS] revision=%s rejected_kind=%s count=%s closest=%s",
                     revision,key,rejected[key],samples[:5])
    APP_LOG.info("[ROUTE_ANALYSIS] revision=%s graph_nodes=%d edges=%d terminals=%s links=%d rejected=%s rules=%s",
                 revision,len(nodes),len(edges),{k:len(terminals[k]) for k in ROLES},
                 len(links),dict(rejected),rules)
    for link in links:
        APP_LOG.info("[ROUTE_ANALYSIS] revision=%s link=%s",revision,link)

    all_routes,all_incomplete,approach_results = [],[],[]
    for group in approach.get("groups",[]):
        pid = group["candidate_id"]
        own = members.get(pid,[])
        ends = [nid for nid in own if nodes[nid]["degree"] <= 1]
        starts = [nid for nid in ends if nid not in linked_out]
        if not any(nid in linked_out for nid in ends) and starts and point is not None:
            starts = [min(starts,key=lambda nid:_distance(nodes[nid]["point"],point))]
        if not starts:
            starts = ends or own[:1]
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
            possible = [(eid,other,rev) for eid,other,rev in adj[nid] if other not in visited]
            if not possible:
                save(nid,trail,"no_further_connection",flags)
                continue
            for eid,other,rev in reversed(possible):
                edge = edges[eid]
                more = (*flags,"inferred_gap_review") if edge["kind"] == "inferred_gap" else flags
                stack.append((other,(*trail,(eid,rev)),visited|{other},more))
        routes.sort(key=lambda r:(r["status"] != "connected_candidate",r["end_point"]))
        for i,r in enumerate(routes,1):
            r["route_id"] = pid if len(routes)==1 else f"{pid}-{i}"
            if truncated:
                r["review_flags"] = sorted(set(r["review_flags"]+["search_truncated"]))
            APP_LOG.info("[ROUTE_ANALYSIS] revision=%s route=%s status=%s P=%s I=%s E=%s reason=%s flags=%s",
                         revision,r["route_id"],r["status"],pid,r["intersection_ids"],
                         r["exit_ids"],r["reason"],r["review_flags"])
        count = len(routes)
        for i,r in enumerate(incomplete,1):
            r["route_id"] = f"{pid}-Q{i}"
            APP_LOG.info("[ROUTE_ANALYSIS] revision=%s incomplete=%s end=%s I=%s E=%s reason=%s flags=%s",
                         revision,r["route_id"],r["end_point"],r["intersection_ids"],r["exit_ids"],r["reason"],r["review_flags"])
        all_incomplete.extend(incomplete)
        approach_results.append({"approach_id":pid,"start_nodes":starts,
                                 "route_count":len(routes),"connected_count":count,
                                 "incomplete_count":incomplete_count,"incomplete_retained":len(incomplete),"states":states,
                                 "search_truncated":truncated,
                                 "status":"search_truncated" if truncated else "candidate" if routes else "no_centerline"})
        all_routes.extend(routes)
        APP_LOG.info("[ROUTE_ANALYSIS] revision=%s approach_summary=%s",revision,approach_results[-1])
    APP_LOG.info("[ROUTE_ANALYSIS] revision=%s geometry_issues=%s",revision,issues)
    return {"method":"skeleton_all_simple_paths_v2_interior_links","rules":rules,
            "status":"candidate_needs_review" if all_routes else "insufficient_evidence",
            "route_count":len(all_routes),
            "connected_count":sum(r["status"]=="connected_candidate" for r in all_routes),
            "search_truncated":any(a["search_truncated"] for a in approach_results),
            "approaches":approach_results,"routes":all_routes,"links":links,
            "incomplete_routes":all_incomplete,
            "incomplete_count":sum(a["incomplete_count"] for a in approach_results),
            "graph":{"nodes":list(nodes.values()),"edges":[e for e in edges.values() if not e.get("superseded")]},
            "rejected_link_counts":dict(rejected),"rejected_link_samples":dict(rejected_samples),
            "geometry_issues":issues,
            "limitations":["2d_crossings_not_proven_connections","interior_links_are_hypotheses",
                           "existing_p_i_e_candidate_roi_limits","same_color_p_e_fragments_not_bridged"]}
