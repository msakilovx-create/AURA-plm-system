"""Single-sheet, multirow layout with obstacle-aware orthogonal routing."""
from collections import deque
import heapq
import math


def build_scheme(owner):
    from .documents import Page, children, development_class, scheme_box, scheme_fields, title_block
    width=76
    queue=deque([(owner,"0",None,0,frozenset())]);records=[]
    while queue:
        node,label,parent,depth,ancestors=queue.popleft()
        identity=node.get("id") or id(node)
        if identity in ancestors:raise ValueError("Cycle in assembly structure")
        height=sum(max(6,len(lines)*4.5+3) for lines in scheme_fields(node,width))
        records.append(dict(node=node,label=label,parent=parent,depth=depth,height=height))
        if development_class(node) not in ("borrowed","purchased"):
            ordered=sorted(children(node),key=lambda pair:pair[1].get("navOrder",0))
            for index,(_kind,child) in enumerate(ordered,1):
                queue.append((child,label+"."+str(index),label,depth+1,ancestors|{identity}))
    count=max(1,len(records)-1)
    columns=max(2,math.ceil(math.sqrt(count*45/100*1.414)))
    columns=min(columns,max(2,count))
    positions={};y=18
    levels={}
    for record in records:levels.setdefault(record["depth"],[]).append(record)
    content_width=columns*104
    for depth,level in levels.items():
        for offset in range(0,len(level),columns):
            row=level[offset:offset+columns]
            row_height=max(r["height"] for r in row)
            start=30+(content_width-((len(row)-1)*104+width))/2
            for index,record in enumerate(row):
                positions[record["label"]]=(start+index*104,y,record["height"])
            y+=row_height+24
    need_w,need_h=content_width+60,y+65
    # One physical sheet. Choose an ISO format if it fits; exceptionally large
    # trees get a larger single vector sheet, never hidden continuation pages.
    formats=((420,297),(594,420),(841,594),(1189,841))
    paper_w,paper_h=next(((w,h) for w,h in formats if w>=need_w and h>=need_h),
                        (math.ceil(need_w/10)*10,math.ceil(need_h/10)*10))
    # Centre the diagram independently of unused paper margins.
    shift=(paper_w-need_w)/2
    positions={key:(x+shift,yy,h) for key,(x,yy,h) in positions.items()}
    page=Page(paper_w,paper_h);page.rect(20,5,paper_w-25,paper_h-10)
    boxes=[(x,yy,width,h) for x,yy,h in positions.values()]
    xs=sorted({25,paper_w-10}|{v for x,yy,w,h in boxes for v in (x-7,x+w/2,x+w+7)})
    ys=sorted({10,y}|{v for x,yy,w,h in boxes for v in (yy-7,yy+h/2,yy+h+7)})
    x_index={v:i for i,v in enumerate(xs)};y_index={v:i for i,v in enumerate(ys)}
    # A 2 mm exclusion zone also protects the arrowheads at bends.
    def obstructed(x1,y1,x2,y2):
        for x,yy,w,h in boxes:
            if x1==x2:
                if x-2<x1<x+w+2 and max(min(y1,y2),yy-2)<min(max(y1,y2),yy+h+2):return True
            elif yy-2<y1<yy+h+2 and max(min(x1,x2),x-2)<min(max(x1,x2),x+w+2):return True
        return False
    edges={}
    used={}
    drawn=set()
    def draw(a,b):
        if a==b:return
        key=tuple(sorted((a,b)))
        if key not in drawn:
            drawn.add(key);page.routes.append((*a,*b));page.line(*a,*b)
    def search(start,end,parent):
        start=(x_index[start[0]],y_index[start[1]],-1)
        goal=(x_index[end[0]],y_index[end[1]])
        best={start:0};previous={};heap=[(0,0,start)]
        while heap:
            _estimate,cost,state=heapq.heappop(heap)
            if cost!=best.get(state):continue
            ix,iy,axis=state
            if (ix,iy)==goal:
                path=[]
                while state in previous:
                    path.append((xs[state[0]],ys[state[1]]));state=previous[state]
                return [(xs[state[0]],ys[state[1]])]+list(reversed(path))
            for dx,dy,new_axis in ((1,0,0),(-1,0,0),(0,1,1),(0,-1,1)):
                nx,ny=ix+dx,iy+dy
                if not (0<=nx<len(xs) and 0<=ny<len(ys)):continue
                a,b=(xs[ix],ys[iy]),(xs[nx],ys[ny]);edge=tuple(sorted((a,b)))
                if edge not in edges:edges[edge]=not obstructed(*a,*b)
                if not edges[edge]:continue
                distance=abs(a[0]-b[0])+abs(a[1]-b[1])
                penalty=8 if axis!=-1 and axis!=new_axis else 0
                if edge in used and used[edge]!=parent:penalty+=40
                new_cost=cost+distance+penalty
                next_state=(nx,ny,new_axis)
                if new_cost<best.get(next_state,float('inf')):
                    best[next_state]=new_cost;previous[next_state]=state
                    heuristic=abs(b[0]-end[0])+abs(b[1]-end[1])
                    heapq.heappush(heap,(new_cost+heuristic,new_cost,next_state))
        raise ValueError("No free routing corridor")
    for record in records[1:]:
        x,yy,h=positions[record["label"]]
        px,py,ph=positions[record["parent"]]
        start=(x-7,yy+h/2);end=(px+width/2,py+ph+7)
        path=[(x,yy+h/2)]+search(start,end,record["parent"])+[(px+width/2,py+ph)]
        # Merge collinear grid edges to keep bend arrowheads meaningful.
        points=[]
        for point in path:
            if len(points)>=2 and ((points[-2][0]==points[-1][0]==point[0]) or (points[-2][1]==points[-1][1]==point[1])):
                points[-1]=point
            else:points.append(point)
        for a,b in zip(path,path[1:]):
            draw(a,b);used[tuple(sorted((a,b)))]=record["parent"]
        for a,b in zip(points,points[1:]):
            dx=0 if b[0]==a[0] else (1 if b[0]>a[0] else -1)
            dy=0 if b[1]==a[1] else (1 if b[1]>a[1] else -1)
            page.arrow(*b,dx,dy)
    for record in records:
        x,yy,h=positions[record["label"]]
        scheme_box(page,record["node"],x,yy)
    title_block(page,owner,1,1,scheme=True)
    return [page]
