"""Direction-independent yellow road-line candidates from visible pixel regions."""
from __future__ import annotations

import logging
import math
from collections import Counter, defaultdict

import cv2
import numpy as np

from src.analysis.findings import unknown
from src.analysis.line_grouping import normalize_center_line_grouping
from src.analysis.input_tool.color_config import hsv_mask
from src.analysis.input_tool.route_graph import _pixel_graph, _outward
from src.core.app_logging import TRACE

LOG = logging.getLogger("map_validator." + __name__.removeprefix("src."))
MIN_LENGTH = 14.0
MIN_BRANCH = 8.0
SHORT_GAP = 8.0
MIN_OCCLUSION_RATIO = .65
MAX_UNCOVERED = 4


def _length(path):
    return sum(math.hypot(b[0]-a[0], b[1]-a[1]) for a,b in zip(path,path[1:]))


def _summary(paths):
    longest = max(paths, key=_length)
    a,b = longest[0],longest[-1]
    angle = math.degrees(math.atan2(b[1]-a[1], b[0]-a[0])) % 180
    point = longest[len(longest)//2]
    return {"endpoints":[a,b], "point":point, "paths":paths,
            "length_px":round(sum(map(_length,paths)),2), "angle_deg":round(angle,2),
            "orientation":"horizontal" if min(angle,180-angle)<=22.5 else
            "vertical" if abs(angle-90)<=22.5 else "diagonal"}


def detect_yellow_lines(image, point, overlay, *, roi, grouping_rules=None):
    if point is None or roi is None:
        return unknown("현재 위치 또는 검색 ROI가 확인되지 않아 노란 선형을 분석하지 않았습니다.")
    h,w = image.shape[:2]
    x0,y0,x1,y1 = map(int,roi)
    x0,y0,x1,y1 = max(0,x0),max(0,y0),min(w,x1),min(h,y1)
    if x1<=x0 or y1<=y0:
        return unknown("노란 선형 검색 ROI가 유효하지 않습니다.")
    crop = image[y0:y1,x0:x1]
    hsv = cv2.cvtColor(crop,cv2.COLOR_BGR2HSV)
    mask = hsv_mask(hsv,"yellow")
    count,labels,stats,_ = cv2.connectedComponentsWithStats(mask,connectivity=8)
    rules = normalize_center_line_grouping(grouping_rules)
    groups,segments,terminals = [],[],[]
    rejected_components = Counter()
    for label in range(1,count):
        x,y,bw,bh,area = map(int,stats[label])
        if area < MIN_LENGTH or math.hypot(bw,bh)<MIN_LENGTH:
            rejected_components["too_small"] += 1
            continue
        component = np.uint8(labels[y:y+bh,x:x+bw]==label)*255
        # Reject compact blobs before thinning. A curved thin stroke can have a
        # square bounding box, so do not filter by bounding-box aspect ratio.
        distance = cv2.distanceTransform(np.pad(component,1),cv2.DIST_L2,5)
        width = max(1.,float(np.median(distance[distance>0]))*2-1)
        if area < 2*width*width:
            rejected_components["compact"] += 1
            continue
        nodes,chains = _pixel_graph(component,(x+x0,y+y0))
        chains = [(a,b,path) for a,b,path in chains if _length(path)>=MIN_BRANCH]
        if not chains or sum(_length(path) for _,_,path in chains)<MIN_LENGTH:
            rejected_components["short_skeleton"] += 1
            continue
        index = len(groups)
        gid = f"CG{index+1}"
        paths = []
        member_ids = []
        for a,b,path in chains:
            sid = f"Y{len(segments)+1}"
            # Simplify the real polyline, not a fitted chord across the bend.
            poly = cv2.approxPolyDP(np.asarray(path,np.int32).reshape(-1,1,2),.65,False).reshape(-1,2).tolist()
            if len(poly)<2:
                poly = path
            paths.append(poly)
            member_ids.append(sid)
            segments.append({"candidate_id":sid,"first_pass_group_id":gid,**_summary([poly])})
            for key,at_start in ((a,True),(b,False)):
                if nodes[key]["degree"] != 1:
                    continue
                tangent = _outward(path,at_start,15)
                if tangent is not None:
                    terminals.append((index,path[0] if at_start else path[-1],tangent,width))
        groups.append({"group_id":gid,"component_label":label,"pixel_count":area,
                       "bbox":[x+x0,y+y0,x+x0+bw,y+y0+bh],"width_estimate_px":round(width,2),
                       "member_ids":member_ids,"member_count":len(member_ids),**_summary(paths)})
    # Actual connected pixels have already been grouped. Only true gaps between
    # distinct components need the user's endpoint settings. Require local
    # forward tangents and a much tighter lateral guard than the UI maximum.
    cos_limit = math.cos(math.radians(rules["angle_tolerance_deg"]))
    parent = list(range(len(groups)))
    def find(i):
        while parent[i]!=i:
            parent[i]=parent[parent[i]]
            i=parent[i]
        return i
    comparisons,eligible = [],[]
    rejected = Counter()
    for ai,(ga,pa,va,wa) in enumerate(terminals):
        for bi in range(ai+1,len(terminals)):
            gb,pb,vb,wb=terminals[bi]
            if ga==gb:
                continue
            delta = np.asarray(pb,dtype=float)-pa
            gap = float(np.linalg.norm(delta))
            if gap>rules["max_gap_px"] or gap==0:
                rejected["endpoint_distance"]+=1
                continue
            direction=delta/gap
            axis=float(np.clip(np.dot(va,-vb),-1,1))
            ca,cb=float(np.dot(va,direction)),float(np.dot(vb,-direction))
            angle=math.degrees(math.acos(axis))
            lateral=max(abs(float(va[0]*delta[1]-va[1]*delta[0])),abs(float(vb[0]*delta[1]-vb[1]*delta[0])))
            lateral_limit=min(rules["perpendicular_tolerance_px"],max(3.,min(wa,wb)*.8+1))
            detail={"from_group":groups[ga]["group_id"],"to_group":groups[gb]["group_id"],
                    "from_endpoint":pa,"to_endpoint":pb,"distance_px":round(gap,2),
                    "angle_difference_deg":round(angle,2),"perpendicular_px":round(lateral,2),
                    "lateral_limit_px":round(lateral_limit,2),"tangent_cos":[round(ca,3),round(cb,3)]}
            reason=None
            if axis<cos_limit or min(ca,cb)<cos_limit:
                reason="tangent"
            elif lateral>lateral_limit:
                reason="parallel_offset"
            else:
                xy=np.rint(np.linspace(pa,pb,max(3,math.ceil(gap)+1))).astype(int)-[x0,y0]
                xy=xy[np.r_[True,np.any(np.diff(xy,axis=0)!=0,axis=1)]]
                ll=labels[xy[:,1],xy[:,0]]
                aa,bb=groups[ga]["component_label"],groups[gb]["component_label"]
                start=0
                while start<len(ll) and ll[start]==aa:
                    start+=1
                end=len(ll)-1
                while end>=0 and ll[end]==bb:
                    end-=1
                if start>end or np.any(ll[start:end+1]!=0):
                    reason="intervening_yellow"
                else:
                    middle=xy[start:end+1]
                    if gap<=SHORT_GAP:
                        detail["connection_evidence"]="short_gap"
                    else:
                        # Visible non-yellow paint (e.g. green/blue/white) must
                        # explain most of a longer gap; do not bridge black road.
                        values=hsv[middle[:,1],middle[:,0]]
                        hits=(values[:,2]>=100)&((values[:,1]>=100)|(values[:,2]>=185))
                        ratio=float(hits.mean())
                        longest=run=0
                        for hit in hits:
                            run=0 if hit else run+1
                            longest=max(longest,run)
                        detail.update(occlusion_ratio=round(ratio,3),max_uncovered=longest)
                        if ratio<MIN_OCCLUSION_RATIO or longest>MAX_UNCOVERED:
                            reason="insufficient_occlusion"
                        else:
                            detail["connection_evidence"]="visible_occlusion"
            detail.update(status="FAIL" if reason else "ELIGIBLE",reason=reason or "eligible")
            pos=len(comparisons)
            comparisons.append(detail)
            if reason:
                rejected[reason]+=1
            else:
                eligible.append((gap,lateral,ai,bi,pos))
    used=set()
    accepted=[]
    for _,_,ai,bi,pos in sorted(eligible):
        ga,gb=terminals[ai][0],terminals[bi][0]
        detail=comparisons[pos]
        if ai in used or bi in used or find(ga)==find(gb):
            reason="endpoint_in_use" if ai in used or bi in used else "already_connected"
            detail.update(status="FAIL",reason=reason)
            rejected[reason]+=1
            continue
        used.update((ai,bi))
        parent[find(gb)]=find(ga)
        detail.update(status="PASS",reason="connected")
        accepted.append((ga,detail))
    components=defaultdict(list)
    for i,g in enumerate(groups):
        components[find(i)].append(g)
    final=[]
    for root,members in components.items():
        paths=[p for g in members for p in g["paths"]]
        ids=[sid for g in members for sid in g["member_ids"]]
        bridges=[d for i,d in accepted if find(i)==root]
        final.append({**_summary(paths),"member_ids":ids,"member_count":len(ids),
                      "first_pass_group_ids":[g["group_id"] for g in members],
                      "first_pass_group_count":len(members),
                      "inferred_connections":[[d["from_endpoint"],d["to_endpoint"]] for d in bridges],
                      "original_color_pixels":sum(g["pixel_count"] for g in members)})
    final.sort(key=lambda g:(-g["length_px"],g["point"]))
    mapping={}
    for n,g in enumerate(final,1):
        g["group_id"]=f"C{n}"
        for cg in g["first_pass_group_ids"]:
            mapping[cg]=g["group_id"]
        for path in g["paths"]:
            cv2.polylines(overlay,[np.asarray(path,np.int32)],False,(255,165,0),2,cv2.LINE_AA)
        p=tuple(g["point"])
        cv2.circle(overlay,p,4,(255,190,0),-1,cv2.LINE_AA)
        cv2.putText(overlay,g["group_id"],(p[0]+8,p[1]-8),cv2.FONT_HERSHEY_SIMPLEX,.6,(255,205,40),1,cv2.LINE_AA)
    for s in segments:
        s["group_id"]=mapping[s["first_pass_group_id"]]
    for _,d in accepted:
        d["final_group"]=mapping[d["from_group"]]
    LOG.debug("[CENTER_REGION] yellow_pixels=%d components=%d retained=%d C=%d rejected_components=%s",int(np.count_nonzero(mask)),count-1,len(groups),len(final),dict(rejected_components))
    for g in final:
        LOG.log(TRACE,"[CENTER_REGION] candidate=%s members=%s length=%.2f observed_paths=%d inferred_connections=%s",g["group_id"],g["first_pass_group_ids"],g["length_px"],len(g["paths"]),g["inferred_connections"])
    diag={"strategy":"yellow_pixel_components_local_endpoint_v1","first_pass_group_count":len(groups),
          "second_pass_group_count":len(final),"candidate_pairs":len(comparisons)+rejected["endpoint_distance"],
          "eligible_pairs":len(eligible),"accepted_connection_count":len(accepted),
          "accepted_connections":[d for _,d in accepted],"rejected_pairs_by_reason":dict(rejected),
          "pair_comparisons":comparisons,"second_pass_settings":rules}
    return {"value":None,"confidence":None,"method":"local_yellow_region_polylines_v1",
            "reason":"노란 중앙선과 도로 외곽선 후보입니다. 실제 차로 수와 선형은 사람 검수가 필요합니다.",
            "roi":[x0,y0,x1,y1],"total_segments":len(segments),"shown_segments":len(segments),"omitted_segments":0,
            "line_candidates":segments,"line_groups":final,"group_count":len(final),"shown_points":len(final),"omitted_points":0,
            "grouping_complete":True,"first_pass_group_count":len(groups),"first_pass_line_groups":groups,
            "second_pass_group_count":len(final),"second_pass_diagnostics":diag,
            "grouping_rules":{**rules,"axis_tolerance_deg":None,"max_axial_gap_px":SHORT_GAP,
                              "max_endpoint_distance_px":rules["max_gap_px"],"strategy":diag["strategy"],
                              "first_pass":None,"second_pass":rules,"min_length_px":MIN_LENGTH,
                              "min_occlusion_ratio":MIN_OCCLUSION_RATIO,"max_uncovered_px":MAX_UNCOVERED},
            "rejected_components":dict(rejected_components),"yellow_pixels":int(np.count_nonzero(mask))}
