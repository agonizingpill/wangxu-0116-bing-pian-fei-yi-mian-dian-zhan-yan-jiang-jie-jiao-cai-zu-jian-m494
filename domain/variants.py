"""Resolve balanced teaching evidence packs under budget and source permissions."""
from itertools import product

from domain import manuals, parse, program, samples
from runtime.errors import BusinessError


def pack(conn,key):
    return parse.lookup(conn.execute("SELECT * FROM packs WHERE code=?",(key,)),"evidence pack")


def ranked_fragments(conn,station):
    score_default,scores=samples.scores(conn,station["craft"],station["start_at"])
    return conn.execute(
        "SELECT e.*,b.epoch,COALESCE(b.licence_until,'') licence_until FROM excerpts e "
        "JOIN booklets b ON b.code=e.booklet WHERE b.craft=? AND b.state='open' "
        "AND b.licence_until>=? AND e.min_level<=? ORDER BY e.code",
        (station["craft"],station["start_at"][:10],station["audience_level"]),
    ).fetchall(),score_default,scores


def choose(station, rows, default, probabilities, *, phases=None, budget=None):
    phases=manuals.PARTS if phases is None else tuple(phases)
    budget=station["mins"] if budget is None else budget
    groups={kind:[] for kind in phases}
    for row in rows:
        if row["kind"] not in groups:
            continue
        score=probabilities.get(row["code"],default)
        groups[row["kind"]].append((row,score))
    # Keep the shortest best-scoring excerpt at each minute length. This preserves the optimum feasible bundle.
    options=[]
    for kind in phases:
        explicit={}
        for row,score in sorted(groups[kind],key=lambda item:(-item[1],item[0]["code"])):
            explicit.setdefault(row["minutes"],(row,score))
        options.append(list(explicit.values()))
    fits=(pick for pick in product(*options) if sum(r["minutes"] for r,_ in pick)<=budget)
    try:
        best=min(fits,key=lambda pick:(-sum(f for _,f in pick),sum(r["minutes"] for r,_ in pick),
                                       tuple(r["code"] for r,_ in pick)))
    except ValueError as error:
        raise BusinessError("No complete teaching pack fits the station time and current permissions") from error
    used=sum(row["minutes"] for row,_ in best)
    ordered=[(row,score,"primary") for row,score in best]
    for row,_ in best:
        alternate=[(r,p) for r,p in groups[row["kind"]]
                   if r["code"]!=row["code"] and used-row["minutes"]+r["minutes"]<=budget]
        if alternate:
            change,score=min(alternate,key=lambda item:(-item[1],item[0]["minutes"],item[0]["code"]))
            ordered.append((change,score,"alternate"))
    return used,ordered


def issue(conn,body,_role):
    key=parse.code(body["code"],"evidence pack")
    event=program.station(conn,body["station"])
    if event["state"]!="booked":
        raise BusinessError("Only a booked demonstration may issue a new evidence pack")
    badge=program.qualified(conn,event)
    duration,fragments=choose(event,*ranked_fragments(conn,event))
    conn.execute("UPDATE packs SET state='superseded' WHERE station=? AND state='issued'", (event["station"],))
    conn.execute("INSERT INTO packs VALUES(?,?,?,?,?,?,'issued')",
                 (key,event["station"],event["revision"],badge["revision"],duration,len(fragments)))
    conn.executemany("INSERT INTO candidates VALUES(?,?,?,?,?,?)",
                     [(key,index,row["code"],row["epoch"],score,status)
                      for index,(row,score,status) in enumerate(fragments,1)])
    return inspect(conn,{"pack":key},"operator")


def station_selections(conn,station_code):
    """One witnessed selection per phase gathered from every pack ever issued to the station."""
    rows=conn.execute(
        "SELECT e.code AS excerpt,e.caption,e.kind AS phase,e.minutes,e.source_page AS page,"
        "b.code AS booklet,b.state AS source_state,b.epoch "
        "FROM uses u JOIN sightings s ON s.id=u.sighting JOIN packs p ON p.code=s.pack "
        "JOIN excerpts e ON e.code=s.excerpt JOIN booklets b ON b.code=e.booklet "
        "WHERE p.station=? AND u.mark='selected' ORDER BY u.selected,s.id",
        (station_code,),
    ).fetchall()
    chosen={}
    for row in rows:
        if row["phase"] in chosen and chosen[row["phase"]]["excerpt"]!=row["excerpt"]:
            raise BusinessError("Two witnessed selections disagree on one teaching phase")
        chosen.setdefault(row["phase"],row)
    return chosen


def reissue(conn,body,_role):
    key=parse.code(body["code"],"evidence pack")
    event=program.station(conn,body["station"])
    if event["state"] not in ("booked","live"):
        raise BusinessError("Only a booked or live demonstration may re-plan evidence")
    badge=program.qualified(conn,event)
    current=conn.execute("SELECT * FROM packs WHERE station=? AND state='issued'",
                         (event["station"],)).fetchone()
    if current is None:
        raise BusinessError("Station has no issued evidence pack to re-plan")
    carried=station_selections(conn,event["station"])
    if len(carried)==len(manuals.PARTS):
        raise BusinessError("Every teaching phase already holds a witnessed selection")
    consumed=sum(row["minutes"] for row in carried.values())
    remaining=event["mins"]-consumed
    if remaining < 0:
        raise BusinessError("Witnessed selections already exceed the station teaching time")
    unfinished=[kind for kind in manuals.PARTS if kind not in carried]
    rows,default,scores=ranked_fragments(conn,event)
    covered={row["kind"] for row in rows}
    missing=[kind for kind in unfinished if kind not in covered]
    try:
        duration,fragments=choose(event,rows,default,scores,phases=unfinished,budget=remaining)
    except BusinessError as error:
        detail=[f"remaining budget {remaining} minutes"]
        if missing:
            detail.append("uncovered phases "+",".join(missing))
        raise BusinessError(
            "Re-planning cannot cover every unfinished phase: "+"; ".join(detail)) from error
    conn.execute("UPDATE packs SET state='superseded' WHERE code=?", (current["code"],))
    conn.execute("INSERT INTO packs VALUES(?,?,?,?,?,?,'issued')",
                 (key,event["station"],event["revision"],badge["revision"],duration,len(fragments)))
    conn.executemany("INSERT INTO candidates VALUES(?,?,?,?,?,?)",
                     [(key,index,row["code"],row["epoch"],score,status)
                      for index,(row,score,status) in enumerate(fragments,1)])
    plan=inspect(conn,{"pack":key},"operator")
    plan["carried"]=[
        {"phase":row["phase"],"excerpt":row["excerpt"],"minutes":row["minutes"],
         "source_open":row["source_state"]=="open"}
        for row in (carried[kind] for kind in manuals.PARTS if kind in carried)
    ]
    plan["remaining_minutes"]=remaining
    return plan


def usable(conn,record,excerpt):
    if record["state"]=="superseded":
        raise BusinessError("Evidence pack has been superseded")
    station=program.station(conn,record["station"])
    badge=program.qualified(conn,station)
    if station["state"]=="cancelled" or station["revision"] not in (
        record["station_revision"],record["station_revision"]+1,record["station_revision"]+2,
    ):
        raise BusinessError("Station is no longer eligible for the issued evidence")
    if badge["revision"]!=record["badge_revision"]:
        raise BusinessError("Presenter qualification was revised; issue fresh evidence")
    candidate=conn.execute("SELECT * FROM candidates WHERE pack=? AND excerpt=?",(record["code"],excerpt)).fetchone()
    if candidate is None:
        raise BusinessError("Excerpt was not issued in this pack")
    item=manuals.fragment(conn,excerpt)
    if item["epoch"]!=candidate["epoch"] or not manuals.current_for(
        item,station["craft"],station["start_at"][:10],station["audience_level"],
    ):
        raise BusinessError("Source permission or epoch revoked this excerpt")
    return station,item


def inspect(conn,body,_role):
    record=pack(conn,body["pack"])
    out=[]
    loaded=conn.execute("SELECT * FROM candidates WHERE pack=? ORDER BY position",(record["code"],)).fetchall()
    for item in loaded:
        try:
            _,fragment=usable(conn,record,item["excerpt"])
        except BusinessError as error:
            out.append({"excerpt":item["excerpt"],"position":item["position"],"blocked":str(error)})
        else:
            out.append({"excerpt":item["excerpt"],"caption":fragment["caption"],"source":fragment["booklet"],
                        "page":fragment["source_page"],"phase":fragment["kind"],"minutes":fragment["minutes"],
                        "position":item["position"],"variant":item["status"],"posterior":item["probability"]})
    return {"pack":record,"fragments":out}


def collect(conn,body,_role):
    record=pack(conn,body["pack"])
    if record["state"]!="issued" or program.station(conn,record["station"])["state"]!="finished":
        raise BusinessError("Collection requires a completed floor demonstration")
    event=program.station(conn,record["station"])
    selected=station_selections(conn,event["station"])
    if sorted(selected)!=sorted(manuals.PARTS):
        raise BusinessError("Completed evidence requires one witnessed selection per phase")
    excerpts=[selected[kind] for kind in manuals.PARTS]
    if sum(row["minutes"] for row in excerpts)>event["mins"]:
        raise BusinessError("Witnessed alternates exceed the teaching time")
    conn.execute("UPDATE packs SET state='collected' WHERE code=?",(record["code"],))
    out=[]
    for row in excerpts:
        item={"excerpt":row["excerpt"],"caption":row["caption"],"phase":row["phase"],
              "minutes":row["minutes"],"source_state":row["source_state"]}
        if row["source_state"]=="open":
            item.update({"booklet":row["booklet"],"page":row["page"]})
        out.append(item)
    return {"pack":pack(conn,record["code"]),"selected":out}
