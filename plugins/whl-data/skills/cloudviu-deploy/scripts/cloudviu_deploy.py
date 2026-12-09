#!/usr/bin/env python3
"""
cloudviu-deploy : วางแผน deploy (ใครลงร้านไหนวันไหน) ใน CloudViu แทน data admin
ใช้ login / บัญชีของ cloudviu-connector (โฟลเดอร์ข้างกัน)

  # คัดลอกแผนของวันหนึ่งไปวันอื่น (ร้านเดิม คนเดิม)
  python cloudviu_deploy.py --account <บัญชี> --org <id> deploy-copy --job <job> --from-day 2026-12-14 --to-day 2026-12-15 [--yes]
  # วางแผนจากไฟล์ CSV (คอลัมน์ date, outletId, userId) - ร้านเดียววันเดียวหลายคน = หลายแถว
  python cloudviu_deploy.py --account <บัญชี> --org <id> deploy-file --job <job> --file plan.csv [--yes]
  # เปลี่ยนคนในร้านที่ลงผิด: --replace / เพิ่มคนที่สองเข้าร้านที่มีคนแล้ว: --add-extra (ใช้กับ deploy-copy / deploy-file)
  # ลบ entry ที่ยังไม่เริ่มงาน (pending)
  python cloudviu_deploy.py --account <บัญชี> --org <id> deploy-delete --job <job> --entries <id> [<id>...] [--yes]

ทุกคำสั่งเป็น dry-run โดยค่าเริ่มต้น: แสดงสิ่งที่จะเปลี่ยน แล้วหยุด ต้องใส่ --yes ถึงจะเขียนจริง
วิธีเขียน: ดาวน์โหลดเทมเพลต entry ของวันเป้าหมาย (ระบบเติมแผนเดิมมาให้ ร้านหลายคน = แถวร้านซ้ำ) -> เช็คว่าตรงกับแผนจริง
-> เติมช่องว่าง/เพิ่มแถวร้านซ้ำ -> อัปโหลด -> อ่านกลับเทียบทุกช่อง
แผนเดิมจึงไม่หายไม่ว่าระบบจะ "แทนที่" หรือ "เพิ่ม" / ไม่แตะวันที่มีคนเช็คอินแล้ว / log ที่ ~/.cloudviu/logs/deploy_log.csv
หมายเหตุ: เป็น API ภายในของ CloudViu ไม่ใช่ API ทางการ อาจเปลี่ยนได้ทุกเมื่อ
"""
import argparse
import collections
import csv
import datetime as dt
import gzip
import io
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
CONNECTOR_DIR = os.path.abspath(os.path.join(HERE, "..", "..", "cloudviu-connector", "scripts"))
ROUTE_ENTRIES = "routes/_app.jobs.$id.deployment-entries"
HOME = os.environ.get("CLOUDVIU_HOME") or os.path.join(os.path.expanduser("~"), ".cloudviu")
LOG_PATH = os.path.join(HOME, "logs", "deploy_log.csv")
MAX_DAYS = 31
ID_RE = re.compile(r"\(ID:\s*(\d+)\)")


def connector(account, org):
    if not os.path.isfile(os.path.join(CONNECTOR_DIR, "cloudviu.py")):
        sys.exit(f"ERROR: ไม่พบ cloudviu-connector ที่ {CONNECTOR_DIR}")
    sys.path.insert(0, CONNECTOR_DIR)
    saved, sys.argv = sys.argv, ["cloudviu.py", "--account", account, "--org", str(org)]
    try:
        import cloudviu
    finally:
        sys.argv = saved
    return cloudviu


def need_openpyxl():
    try:
        import openpyxl  # noqa: F401
        return openpyxl
    except ImportError:
        sys.exit("ERROR: ต้องมี openpyxl - ให้ผู้ใช้รันเอง: python -m pip install openpyxl")


def send(s, method, url, body=None, content_type=None):
    req = urllib.request.Request(url, data=body, method=method)
    if content_type:
        req.add_header("Content-Type", content_type)
    try:
        r = s.opener.open(req, timeout=120)
        code, h, raw = r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        code, h, raw = e.code, e.headers, e.read()
    if h.get("Content-Encoding") == "gzip":
        raw = gzip.decompress(raw)
    return code, raw


def reply_info(c, raw):
    """ผลของ action: หา success / error / errorList ใน turbo-stream (หรือ JSON)"""
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
    try:
        d = c.decode_turbo(text)
    except ValueError:
        try:
            d = json.loads(text)
        except ValueError:
            return {"raw": text[:300]}
    found = {}

    def walk(o):
        if isinstance(o, dict):
            for k in ("success", "error", "errorList", "redirect", "message"):
                if k in o and k not in found:
                    found[k] = o[k]
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(d)
    return found or {"data": json.dumps(d, ensure_ascii=False, default=str)[:300]}


def log(account, org, action, target, code, note):
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    new = not os.path.exists(LOG_PATH)
    with open(LOG_PATH, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["time", "account", "org", "action", "target", "http", "note"])
        w.writerow([dt.datetime.now().isoformat(timespec="seconds"), account, org, action, target, code, note])


def day(v):
    try:
        return dt.date.fromisoformat(str(v)[:10])
    except ValueError:
        sys.exit(f"ERROR: วันที่ไม่ถูกรูปแบบ: {v} (ใช้ YYYY-MM-DD)")


def entries(c, s, job, start, end):
    items, page, meta = [], 1, {}
    while True:
        d = c.fetch_json(s, f"/jobs/{job}/deployment-entries", ROUTE_ENTRIES,
                         {"startAt": start.isoformat(), "endAt": end.isoformat(), "limit": 100, "page": page})
        meta = d.get("job") or meta
        dep = d.get("deployments") or {}
        items += dep.get("items") or []
        if page >= int((dep.get("meta") or {}).get("totalPages") or 1):
            return meta, items
        page += 1


def label(e):
    o = e.get("outlet") or {}
    return f"outlet {e.get('outletId')} {(o.get('name') or '')[:30]} / user {e.get('userId')}"


# ------------------------------------------------------------------ template
def get_template(c, s, job, start, end):
    """เทมเพลต entry ของช่วงวัน (เติมแผนเดิมมาแล้ว) -> (workbook, sheet Deployments, {outletId: [แถว...]}, {date: คอลัมน์}, {userId: ข้อความในชีต Users})
    1 แถว = 1 ช่อง (slot) / ร้านที่มีหลายคนในวันเดียว ระบบให้มาหลายแถว (ชื่อร้านซ้ำ) แถวละคน"""
    opx = need_openpyxl()
    code, raw = send(s, "GET", f"{c.BASE}/jobs/{job}/deployment-template?" +
                     urllib.parse.urlencode({"type": "entry", "startAt": start.isoformat(), "endAt": end.isoformat()}))
    if code != 200 or raw[:2] != b"PK":
        c.die(f"ดาวน์โหลดเทมเพลตไม่สำเร็จ HTTP {code}")
    wb = opx.load_workbook(io.BytesIO(raw))
    if "Deployments" not in wb.sheetnames or "Users" not in wb.sheetnames:
        c.die(f"เทมเพลตหน้าตาเปลี่ยน (ชีต {wb.sheetnames}) - หยุดไว้ก่อน")
    ws = wb["Deployments"]
    if str(ws.cell(1, 1).value or "").strip() != "Outlets/Dates":
        c.die("เทมเพลตหน้าตาเปลี่ยน (A1 ไม่ใช่ Outlets/Dates) - หยุดไว้ก่อน")
    cols = {}
    for col in range(2, ws.max_column + 1):
        v = ws.cell(1, col).value
        if v:
            d_, m_, y_ = str(v).strip().split("/")
            cols[dt.date(int(y_), int(m_), int(d_))] = col
    rows = collections.defaultdict(list)
    for r in range(2, ws.max_row + 1):
        m = ID_RE.search(str(ws.cell(r, 1).value or ""))
        if m:
            rows[int(m.group(1))].append(r)
    users = {}
    for r in range(1, wb["Users"].max_row + 1):
        v = wb["Users"].cell(r, 1).value
        m = ID_RE.search(str(v or ""))
        if m:
            users[int(m.group(1))] = str(v)
    return wb, ws, dict(rows), cols, users


def template_plan(ws, rows, cols):
    """แผนตามที่เทมเพลตแสดง: {(date, outletId): {userId,...}}"""
    plan = collections.defaultdict(set)
    for oid, rs in rows.items():
        for d, col in cols.items():
            for r in rs:
                u = cell_user(ws, r, col)
                if u is not None:
                    plan[(d, oid)].add(u)
    return dict(plan)


def place(ws, rows, cols, users, d, oid, uid):
    """ใส่คนลงช่องว่างของร้านนั้นในวันนั้น - ไม่มีช่องว่างก็เพิ่มแถวร้านซ้ำท้ายตาราง"""
    for r in rows[oid]:
        if cell_user(ws, r, cols[d]) is None and not str(ws.cell(r, cols[d]).value or "").strip():
            ws.cell(r, cols[d]).value = users[uid]
            return
    r = ws.max_row + 1
    ws.cell(r, 1).value = ws.cell(rows[oid][0], 1).value
    ws.cell(r, cols[d]).value = users[uid]
    rows[oid].append(r)


def cell_user(ws, r, col):
    m = ID_RE.search(str(ws.cell(r, col).value or ""))
    return int(m.group(1)) if m else None


def upload(c, s, job, wb):
    buf = io.BytesIO()
    wb.save(buf)
    boundary = "----cvdeploy" + uuid.uuid4().hex
    parts = []
    for k, v in (("action", "upload-template"), ("templateType", "entry")):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="deploy.xlsx"\r\n'
                  "Content-Type: application/vnd.openxmlformats-officedocument.spreadsheetml.sheet\r\n\r\n").encode())
    parts.append(buf.getvalue())
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    return send(s, "POST", f"{c.BASE}/jobs/{job}/deployments.data", b"".join(parts),
                f"multipart/form-data; boundary={boundary}")


# ------------------------------------------------------------------ core
def apply_plan(c, s, a, want):
    """want = {(date, outletId): {userId,...}} -> วางแผนผ่านเทมเพลต (dry-run ถ้าไม่มี --yes)
    ค่าเริ่มต้น: เพิ่มอย่างเดียว / --add-extra: เพิ่มคนเข้าร้านที่มีคนอื่นอยู่ / --replace: ให้คนในร้าน-วันนั้นเป็นตามที่ขอพอดี"""
    want = {k: set(v) for k, v in want.items() if v}
    if not want:
        print("ไม่มีอะไรต้องวาง")
        return
    days = sorted({d for d, _ in want})
    start, end = days[0], days[-1]
    today = dt.date.today()
    if (end - start).days + 1 > MAX_DAYS:
        c.die(f"ช่วงวันเกิน {MAX_DAYS} วัน - แบ่งทำทีละช่วง")
    if start < today:
        c.die(f"วางแผนย้อนหลังไม่ได้ ({start} < วันนี้ {today})")
    meta, cur = entries(c, s, a.job, start, end)
    proj_end = str((meta.get("project") or {}).get("endAt") or "")[:10]
    if proj_end and end.isoformat() > proj_end:
        c.die(f"วัน {end} เลยวันสิ้นสุดโปรเจกต์ ({proj_end})")
    started = [e for e in cur if e.get("status") != "pending"]
    if started:
        c.die(f"มี {len(started)} รายการในช่วง {start}..{end} ที่เริ่มงานแล้ว (เช่น {label(started[0])} {started[0].get('status')}) "
              "- เลือกเฉพาะวันที่ยังไม่มีใครเข้างาน")
    have = collections.defaultdict(set)
    entry_of = {}
    for e in cur:
        k = (day(e["date"]), e["outletId"])
        have[k].add(e["userId"])
        entry_of[(k[0], k[1], e["userId"])] = e
    wb, ws, rows, cols, users = get_template(c, s, a.job, start, end)
    # กันเหนียว: เทมเพลตต้องแสดงแผนตรงกับ API ทุกช่อง ไม่งั้นอัปโหลดแล้วอาจลบคนที่เทมเพลตไม่ได้แสดง
    tp = template_plan(ws, rows, cols)
    diff = [k for k in set(tp) | set(have) if tp.get(k, set()) != have.get(k, set())]
    if diff:
        c.die(f"เทมเพลตไม่ตรงกับแผนจริง {len(diff)} ช่อง (เช่น {diff[0]}: เทมเพลต {sorted(tp.get(diff[0], []))} "
              f"/ จริง {sorted(have.get(diff[0], []))}) - หยุด ไม่อัปโหลด")
    mode = "replace" if getattr(a, "replace", False) else ("extra" if getattr(a, "add_extra", False) else "add")
    adds, removes, same, clash, bad = [], [], [], [], []
    for (d, oid), wset in sorted(want.items()):
        if oid not in rows or d not in cols:
            bad += [(d, oid, u, "ร้านไม่อยู่ในเทมเพลตของ job นี้" if oid not in rows else "วันไม่อยู่ในเทมเพลต") for u in sorted(wset)]
            continue
        bad_u = [u for u in wset if u not in users]
        bad += [(d, oid, u, "คนนี้ไม่อยู่ในรายชื่อที่ deploy ได้ (ชีต Users)") for u in sorted(bad_u)]
        wset = wset - set(bad_u)
        hset = have.get((d, oid), set())
        same += [(d, oid, u) for u in sorted(wset & hset)]
        new = sorted(wset - hset)
        others = sorted(hset - wset)
        if mode == "replace":
            adds += [(d, oid, u) for u in new]
            if wset:
                removes += [(d, oid, u) for u in others]
        elif new and others and mode == "add":
            clash.append((d, oid, new, others))
        else:
            adds += [(d, oid, u) for u in new]
    # ใครอยู่ร้านไหนแต่ละวัน หลังเอาคนที่จะถูกถอดออก - ค่าเริ่มต้นไม่ให้คนเดียวลงหลายร้านในวันเดียว
    booked = collections.defaultdict(set)
    for (d, oid), us in have.items():
        for u in us:
            booked[(d, u)].add(oid)
    for d, oid, u in removes:
        booked[(d, u)].discard(oid)
    busy, keep = [], []
    for d, oid, u in adds:
        other = booked[(d, u)] - {oid}
        if other and not getattr(a, "allow_double", False):
            busy.append((d, oid, u, sorted(other)))
        else:
            keep.append((d, oid, u))
            booked[(d, u)].add(oid)
    adds = keep
    double = sorted({k for k, v in booked.items() if len(v) > 1})
    name = lambda oid: str(ws.cell(rows[oid][0], 1).value)[:40] if oid in rows else f"outlet {oid}"
    print(f"job {a.job} {meta.get('name') or ''} | {start}..{end} | แผนเดิมในช่วงนี้ {len(cur)} รายการ | โหมด {mode}")
    print(f"จะเพิ่มคน {len(adds)} | จะถอดคน {len(removes)} | มีแล้ว (ข้าม) {len(same)} | "
          f"ร้านนั้นมีคนอื่นอยู่แล้ว (ไม่แตะ) {len(clash)} | คนนั้นมีงานร้านอื่นวันนั้นแล้ว (ข้าม) {len(busy)} | ใช้ไม่ได้ {len(bad)}")
    for d, oid, u in adds[:80]:
        print(f"  + {d} {name(oid)} <- user {u}" + (f" (ร้านนี้มีอยู่แล้ว: {sorted(have[(d, oid)])})" if have.get((d, oid)) else ""))
    for d, oid, u in removes[:40]:
        print(f"  - {d} {name(oid)} ถอด user {u} (ลบ entry {entry_of[(d, oid, u)]['id']})")
    for d, oid, u, other in busy[:20]:
        print(f"  . {d} {name(oid)}: user {u} มีงานที่ outlet {other} วันนั้นแล้ว - ข้าม (ใส่ --allow-double ถ้าตั้งใจ)")
    for d, oid, new, others in clash[:20]:
        print(f"  ! {d} {name(oid)}: มี user {others} อยู่แล้ว (ขอ user {new}) - ไม่แตะ "
              "(--replace = เปลี่ยนเป็นคนที่ขอ / --add-extra = เพิ่มเป็นอีกคน)")
    for d, oid, u, why in bad[:20]:
        print(f"  x {d} outlet {oid} user {u}: {why}")
    if double:
        print(f"  ! คนเดียวจะมีหลายร้านในวันเดียว: {[(str(d), u) for d, u in double[:5]]}")
    if not adds and not removes:
        return
    if not a.yes:
        print("dry-run (ยังไม่ได้เขียนอะไร) - ตรวจรายการแล้วใส่ --yes เพื่อวางแผนจริง")
        return

    # 1) ถอดคน: ลบ entry ก่อน แล้วอ่านกลับว่าหายจริง (ลบไม่ได้ = หยุดก่อนลงใครใหม่)
    if removes:
        for d, oid, u in removes:
            eid = entry_of[(d, oid, u)]["id"]
            code, _raw = delete_entry(c, s, a.job, eid)
            log(a.account, c.PROJECT_ID, "deploy-replace-delete", f"job{a.job} entry{eid} {d} outlet{oid} user{u}", code, "")
        _, mid = entries(c, s, a.job, start, end)
        mid_ids = {e["id"] for e in mid}
        still = [x for x in removes if entry_of[x]["id"] in mid_ids]
        print(f"ถอดคนเดิม: สำเร็จ {len(removes) - len(still)}/{len(removes)}")
        if still:
            print(f"!! ลบไม่สำเร็จ {len(still)} รายการ เช่น {still[:3]} - หยุด (ยังไม่ได้ลงคนใหม่)")
            done = [x for x in removes if x not in still]
            if done:
                print("!! ถอดไปแล้ว: " + ", ".join(f"{d} outlet {oid} user {u}" for d, oid, u in done))
            sys.exit(2)
        wb, ws, rows, cols, users = get_template(c, s, a.job, start, end)
        cur_mid = collections.defaultdict(set)
        for e in mid:
            cur_mid[(day(e["date"]), e["outletId"])].add(e["userId"])
        tp = template_plan(ws, rows, cols)
        if any(tp.get(k, set()) != cur_mid.get(k, set()) for k in set(tp) | set(cur_mid)):
            print("!! เทมเพลตหลังถอดคนไม่ตรงกับแผนจริง - หยุด ไม่อัปโหลด")
            print("!! ถอดไปแล้ว ต้องลงคนใหม่ต่อ: " + ", ".join(f"{d} outlet {oid} -> user {u}" for d, oid, u in adds))
            sys.exit(2)

    # 2) ลงคนใหม่ทั้งหมดในอัปโหลดเดียว (ช่องว่างของร้าน / แถวร้านซ้ำเมื่อร้านนั้นมีคนอยู่แล้ว)
    if adds:
        for d, oid, u in adds:
            place(ws, rows, cols, users, d, oid, u)
        code, raw = upload(c, s, a.job, wb)
        info = reply_info(c, raw)
        print(f"อัปโหลด HTTP {code} | ตอบกลับ: {json.dumps(info, ensure_ascii=False, default=str)[:300]}")
    else:
        code, info = 200, {"upload": "ไม่ต้องอัปโหลด (ถอดคนอย่างเดียว)"}
    _, after = entries(c, s, a.job, start, end)
    now = collections.defaultdict(set)
    for e in after:
        now[(day(e["date"]), e["outletId"])].add(e["userId"])
    expect = {k: set(v) for k, v in have.items()}
    for d, oid, u in removes:
        expect[(d, oid)].discard(u)
    for d, oid, u in adds:
        expect.setdefault((d, oid), set()).add(u)
    wrong = [k for k in set(expect) | set(now) if expect.get(k, set()) != now.get(k, set())]
    n_expect = sum(len(v) for v in expect.values())
    dup = [k for k, n in collections.Counter((day(e["date"]), e["outletId"], e["userId"]) for e in after).items() if n > 1]
    print(f"อ่านกลับ: ช่องที่ไม่ตรงกับที่ตั้งใจ {len(wrong)} | ซ้ำ {len(dup)} | รวมตอนนี้ {len(after)} รายการ (ควรเป็น {n_expect})")
    for k in wrong[:10]:
        print(f"!! {k[0]} outlet {k[1]}: ตั้งใจ {sorted(expect.get(k, []))} / จริง {sorted(now.get(k, []))}")
    log(a.account, c.PROJECT_ID, a.cmd, f"job{a.job} {start}..{end} {mode}", code,
        f"add={len(adds)} remove={len(removes)} wrong={len(wrong)} dup={len(dup)} total={len(after)}/{n_expect} "
        f"reply={json.dumps(info, ensure_ascii=False, default=str)[:150]}")
    if wrong or dup or len(after) != n_expect:
        print("!! ผลไม่ตรงกับที่ตั้งใจ - แจ้งผู้ใช้ทันที ห้ามลองซ้ำเอง")
        sys.exit(2)
    print("ตรงกับที่ตั้งใจทุกช่อง")


def delete_entry(c, s, job, eid):
    return send(s, "POST", f"{c.BASE}/jobs/{job}/deployment-entries.data",
                urllib.parse.urlencode({"payload": json.dumps(eid), "action": "delete"}).encode(),
                "application/x-www-form-urlencoded")


def cmd_copy(c, s, a):
    src = day(a.from_day)
    targets = sorted({day(t) for t in a.to_day})
    _, cur = entries(c, s, a.job, src, src)
    if not cur:
        c.die(f"วัน {src} ไม่มีแผนให้คัดลอก")
    if a.outlets:
        keep = {int(x) for x in a.outlets}
        cur = [e for e in cur if e["outletId"] in keep]
    print(f"ต้นแบบ {src}: {len(cur)} รายการ ({len({e['outletId'] for e in cur})} ร้าน) -> วันเป้าหมาย {', '.join(map(str, targets))}")
    want = collections.defaultdict(set)
    for t in targets:
        for e in cur:
            want[(t, e["outletId"])].add(e["userId"])
    apply_plan(c, s, a, want)


def cmd_file(c, s, a):
    want = collections.defaultdict(set)
    with open(a.file, encoding="utf-8-sig") as f:
        rd = csv.DictReader(f)
        need = {"date", "outletId", "userId"}
        if not need <= set(rd.fieldnames or []):
            c.die(f"ไฟล์ต้องมีคอลัมน์ {sorted(need)} (มี {rd.fieldnames})")
        n = 0
        for i, r in enumerate(rd, 2):
            try:
                want[(day(r["date"]), int(r["outletId"]))].add(int(r["userId"]))
                n += 1
            except (ValueError, TypeError):
                c.die(f"แถว {i} อ่านไม่ได้: {r}")
    multi = sum(1 for v in want.values() if len(v) > 1)
    print(f"ไฟล์ {a.file}: {n} แถว / {len(want)} ร้าน-วัน" + (f" (ร้านที่มีหลายคน {multi})" if multi else ""))
    apply_plan(c, s, a, want)


def cmd_delete(c, s, a):
    ids = [int(x) for x in a.entries]
    # หา entry จากช่วงวันกว้างๆ ของ job (ต้องรู้สถานะก่อนลบ)
    start, end = day(a.around) - dt.timedelta(days=31), day(a.around) + dt.timedelta(days=31)
    _, cur = entries(c, s, a.job, start, end)
    by_id = {e["id"]: e for e in cur}
    miss = [i for i in ids if i not in by_id]
    if miss:
        c.die(f"ไม่พบ entry {miss} ใน job {a.job} ช่วง {start}..{end} (ใส่ --around <วันของ entry>)")
    started = [by_id[i] for i in ids if by_id[i].get("status") != "pending"]
    if started:
        c.die(f"entry {[e['id'] for e in started]} เริ่มงานแล้ว - ไม่ลบ")
    for i in ids:
        print(f"  จะลบ: entry {i} | {by_id[i]['date'][:10]} | {label(by_id[i])}")
    if not a.yes:
        print("dry-run - ใส่ --yes เพื่อลบจริง (ย้อนกลับไม่ได้)")
        return
    for i in ids:
        code, raw = delete_entry(c, s, a.job, i)
        _, after = entries(c, s, a.job, start, end)
        gone = i not in {e["id"] for e in after}
        print(f"  entry {i}: HTTP {code} | อ่านกลับ: {'ลบแล้ว' if gone else 'ยังอยู่ ' + json.dumps(reply_info(c, raw), ensure_ascii=False)[:200]}")
        log(a.account, c.PROJECT_ID, "deploy-delete", f"job{a.job} entry{i}", code, "gone" if gone else "still there")
        if not gone:
            sys.exit(2)


def main():
    ap = argparse.ArgumentParser(description="CloudViu วางแผน deploy")
    ap.add_argument("--account", required=True)
    ap.add_argument("--org", type=int, required=True)
    sub = ap.add_subparsers(dest="cmd", required=True)
    cp = sub.add_parser("deploy-copy", help="คัดลอกแผนของวันหนึ่งไปวันอื่น (ร้านเดิม คนเดิม)")
    cp.add_argument("--job", type=int, required=True)
    cp.add_argument("--from-day", required=True)
    cp.add_argument("--to-day", nargs="+", required=True)
    cp.add_argument("--outlets", nargs="+", help="เฉพาะบางร้าน (outletId)")
    cp.add_argument("--yes", action="store_true")
    cp.add_argument("--allow-double", action="store_true", help="ยอมให้คนเดียวมีหลายร้านในวันเดียว")
    cp.add_argument("--replace", action="store_true", help="ให้คนในร้าน-วันนั้นเป็นตามที่ขอพอดี: ถอดคนที่ไม่ได้ขอ (ยังไม่เริ่มงาน) แล้วลงคนที่ขอ")
    cp.add_argument("--add-extra", action="store_true", help="เพิ่มคนเข้าร้านที่มีคนอื่นอยู่แล้ว (ร้านละหลายคน)")
    cp.set_defaults(fn=cmd_copy)
    fl = sub.add_parser("deploy-file", help="วางแผนจาก CSV: date, outletId, userId")
    fl.add_argument("--job", type=int, required=True)
    fl.add_argument("--file", required=True)
    fl.add_argument("--yes", action="store_true")
    fl.add_argument("--allow-double", action="store_true", help="ยอมให้คนเดียวมีหลายร้านในวันเดียว")
    fl.add_argument("--replace", action="store_true", help="ให้คนในร้าน-วันนั้นเป็นตามที่ขอพอดี: ถอดคนที่ไม่ได้ขอ (ยังไม่เริ่มงาน) แล้วลงคนที่ขอ")
    fl.add_argument("--add-extra", action="store_true", help="เพิ่มคนเข้าร้านที่มีคนอื่นอยู่แล้ว (ร้านละหลายคน)")
    fl.set_defaults(fn=cmd_file)
    de = sub.add_parser("deploy-delete", help="ลบ entry ที่ยังไม่เริ่มงาน")
    de.add_argument("--job", type=int, required=True)
    de.add_argument("--entries", nargs="+", required=True)
    de.add_argument("--around", default=dt.date.today().isoformat(), help="วันโดยประมาณของ entry (ค้นหา ±31 วัน)")
    de.add_argument("--yes", action="store_true")
    de.set_defaults(fn=cmd_delete)
    a = ap.parse_args()
    c = connector(a.account, a.org)
    s = c.login()
    a.fn(c, s, a)


if __name__ == "__main__":
    main()
