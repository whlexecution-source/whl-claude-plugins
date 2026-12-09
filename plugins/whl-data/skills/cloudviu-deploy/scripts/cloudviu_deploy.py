#!/usr/bin/env python3
"""
cloudviu-deploy : วางแผน deploy (ใครลงร้านไหนวันไหน) ใน CloudViu แทน data admin
ใช้ login / บัญชีของ cloudviu-connector (โฟลเดอร์ข้างกัน)

  # คัดลอกแผนของวันหนึ่งไปวันอื่น (ร้านเดิม คนเดิม)
  python cloudviu_deploy.py --account <บัญชี> --org <id> deploy-copy --job <job> --from-day 2026-12-14 --to-day 2026-12-15 [--yes]
  # วางแผนจากไฟล์ CSV (คอลัมน์ date, outletId, userId)
  python cloudviu_deploy.py --account <บัญชี> --org <id> deploy-file --job <job> --file plan.csv [--yes]
  # เปลี่ยนคนในร้านที่ลงผิด: ใส่ --replace กับ deploy-copy / deploy-file (ลบคนเดิมแล้วลงคนใหม่ ยืนยันครั้งเดียว)
  # ลบ entry ที่ยังไม่เริ่มงาน (pending)
  python cloudviu_deploy.py --account <บัญชี> --org <id> deploy-delete --job <job> --entries <id> [<id>...] [--yes]

ทุกคำสั่งเป็น dry-run โดยค่าเริ่มต้น: แสดงสิ่งที่จะเปลี่ยน แล้วหยุด ต้องใส่ --yes ถึงจะเขียนจริง
วิธีเขียน: ดาวน์โหลดเทมเพลต entry ของวันเป้าหมาย (ระบบเติมแผนเดิมมาให้) -> เติมเฉพาะช่องที่ว่าง -> อัปโหลด -> อ่านกลับเทียบ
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
    """เทมเพลต entry ของช่วงวัน (เติมแผนเดิมมาแล้ว) -> (workbook, sheet Deployments, {outletId: row}, {date: col}, {userId: ข้อความในชีต Users})"""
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
    rows = {}
    for r in range(2, ws.max_row + 1):
        m = ID_RE.search(str(ws.cell(r, 1).value or ""))
        if m:
            rows[int(m.group(1))] = r
    users = {}
    for r in range(1, wb["Users"].max_row + 1):
        v = wb["Users"].cell(r, 1).value
        m = ID_RE.search(str(v or ""))
        if m:
            users[int(m.group(1))] = str(v)
    return wb, ws, rows, cols, users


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
    """want = {(date, outletId): userId} -> เติมเฉพาะช่องว่างในเทมเพลตของวันเป้าหมาย แล้วอัปโหลด (dry-run ถ้าไม่มี --yes)"""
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
    # วันที่มีคนเริ่มงานแล้ว ห้ามแตะ (ถ้าระบบแทนที่ทั้งช่วง ข้อมูลเช็คอินอาจหลุดจากแผน)
    started = [e for e in cur if e.get("status") != "pending"]
    if started:
        c.die(f"มี {len(started)} รายการในช่วง {start}..{end} ที่เริ่มงานแล้ว (เช่น {label(started[0])} {started[0].get('status')}) "
              "- เลือกเฉพาะวันที่ยังไม่มีใครเข้างาน")
    per_cell = collections.Counter((day(e["date"]), e["outletId"]) for e in cur)
    multi = [k for k, n in per_cell.items() if n > 1]
    if multi:
        c.die(f"ร้าน {multi[0][1]} วัน {multi[0][0]} มีแผนมากกว่า 1 คน - เทมเพลตใส่ได้ช่องละคน หยุดไว้ก่อน (ทำในหน้าเว็บ)")
    wb, ws, rows, cols, users = get_template(c, s, a.job, start, end)
    have = {(day(e["date"]), e["outletId"]): e["userId"] for e in cur}
    entry_at = {(day(e["date"]), e["outletId"]): e for e in cur}
    replace = getattr(a, "replace", False)
    add, same, clash, bad = [], [], [], []
    for (d, oid), uid in sorted(want.items()):
        if oid not in rows or d not in cols:
            bad.append((d, oid, uid, "ร้านไม่อยู่ในเทมเพลตของ job นี้" if oid not in rows else "วันไม่อยู่ในเทมเพลต"))
        elif uid not in users:
            bad.append((d, oid, uid, "คนนี้ไม่อยู่ในรายชื่อที่ deploy ได้ (ชีต Users)"))
        elif have.get((d, oid)) == uid:
            same.append((d, oid, uid))
        elif (d, oid) in have:
            clash.append((d, oid, uid, have[(d, oid)]))
        else:
            add.append((d, oid, uid))
    repl = list(clash) if replace else []
    kept_clash = [] if replace else clash
    # ใครทำงานร้านไหนแต่ละวัน (หลังเอาคนที่ถูกแทนออก) - ค่าเริ่มต้นไม่ให้คนเดียวลงหลายร้านในวันเดียว
    booked = collections.defaultdict(set)
    for (d, oid), u in have.items():
        booked[(d, u)].add(oid)
    for d, oid, uid, old in repl:
        booked[(d, old)].discard(oid)
    busy = []

    def take(items):
        out = []
        for it in items:
            d, oid, uid = it[0], it[1], it[2]
            if booked[(d, uid)] and not getattr(a, "allow_double", False):
                busy.append((d, oid, uid, sorted(booked[(d, uid)])))
            else:
                out.append(it)
                booked[(d, uid)].add(oid)
        return out
    add = take(add)
    repl = take(repl)
    double = sorted({k for k, v in booked.items() if len(v) > 1})
    print(f"job {a.job} {meta.get('name') or ''} | {start}..{end} | แผนเดิมในช่วงนี้ {len(cur)} รายการ")
    print(f"จะเพิ่ม {len(add)} | จะเปลี่ยนคน {len(repl)} | มีแล้ว (ข้าม) {len(same)} | "
          f"ร้านนั้นมีคนอื่นอยู่แล้ว (ไม่แตะ) {len(kept_clash)} | คนนั้นมีงานร้านอื่นวันนั้นแล้ว (ข้าม) {len(busy)} | ใช้ไม่ได้ {len(bad)}")
    for d, oid, uid, other in busy[:20]:
        print(f"  - {d} outlet {oid}: user {uid} มีงานที่ outlet {other} วันนั้นแล้ว - ข้าม (ใส่ --allow-double ถ้าตั้งใจให้ทำ 2 ร้าน)")
    for d, oid, uid in add[:60]:
        print(f"  + {d} outlet {oid} {str(ws.cell(rows[oid], 1).value)[:40]} <- user {uid}")
    for d, oid, uid, old in repl[:60]:
        print(f"  ~ {d} outlet {oid} {str(ws.cell(rows[oid], 1).value)[:40]}: user {old} -> user {uid} "
              f"(ลบ entry {entry_at[(d, oid)]['id']} แล้วลงใหม่)")
    for d, oid, uid, old in kept_clash[:20]:
        print(f"  ! {d} outlet {oid}: แผนเดิมเป็น user {old} (ต้องการ user {uid}) - ไม่เปลี่ยน (ใส่ --replace เพื่อเปลี่ยนคน)")
    for d, oid, uid, why in bad[:20]:
        print(f"  x {d} outlet {oid} user {uid}: {why}")
    if double:
        print(f"  ! คนเดียวจะมีหลายร้านในวันเดียว: {[(str(d), u) for d, u in double[:5]]}")
    if not add and not repl:
        return
    if not a.yes:
        print("dry-run (ยังไม่ได้เขียนอะไร) - ตรวจรายการแล้วใส่ --yes เพื่อวางแผนจริง")
        return

    # 1) เปลี่ยนคน: ลบ entry เดิมก่อน แล้วอ่านกลับว่าหายจริง (ถ้าลบไม่ได้ หยุดก่อนลงคนใหม่)
    removed = []
    if repl:
        for d, oid, uid, old in repl:
            eid = entry_at[(d, oid)]["id"]
            code, _raw = delete_entry(c, s, a.job, eid)
            log(a.account, c.PROJECT_ID, "deploy-replace-delete", f"job{a.job} entry{eid} {d} outlet{oid} user{old}", code, "")
        _, mid = entries(c, s, a.job, start, end)
        mid_ids = {e["id"] for e in mid}
        removed = [r for r in repl if entry_at[(r[0], r[1])]["id"] not in mid_ids]
        still = [r for r in repl if r not in removed]
        print(f"ลบแผนเดิมเพื่อเปลี่ยนคน: สำเร็จ {len(removed)}/{len(repl)}")
        if still:
            print(f"!! ลบไม่สำเร็จ {len(still)} รายการ เช่น {still[:3]} - หยุด (ยังไม่ได้ลงคนใหม่)")
            if removed:
                print("!! รายการที่ลบไปแล้ว ต้องลงคนใหม่ต่อ: " + ", ".join(f"{d} outlet {oid} -> user {uid}" for d, oid, uid, _ in removed))
            sys.exit(2)
        # เทมเพลตใหม่หลังลบ (ช่องของคนเดิมต้องว่างแล้ว)
        wb, ws, rows, cols, users = get_template(c, s, a.job, start, end)
        for d, oid, uid, old in repl:
            if cell_user(ws, rows[oid], cols[d]) is not None:
                print(f"!! ช่อง {d} outlet {oid} ยังไม่ว่างหลังลบ - หยุด")
                print("!! ต้องลงคนใหม่ต่อ: " + ", ".join(f"{dd} outlet {o} -> user {u}" for dd, o, u, _ in removed))
                sys.exit(2)

    # 2) ลงคนใหม่ทั้งหมดในอัปโหลดเดียว
    todo = add + [(d, oid, uid) for d, oid, uid, _ in repl]
    for d, oid, uid in todo:
        ws.cell(rows[oid], cols[d]).value = users[uid]
    code, raw = upload(c, s, a.job, wb)
    info = reply_info(c, raw)
    print(f"อัปโหลด HTTP {code} | ตอบกลับ: {json.dumps(info, ensure_ascii=False, default=str)[:300]}")
    _, after = entries(c, s, a.job, start, end)
    now = {(day(e["date"]), e["outletId"]): e["userId"] for e in after}
    ok = [x for x in todo if now.get((x[0], x[1])) == x[2]]
    changed = {(d, oid) for d, oid, _, _ in repl}
    lost = [k for k, u in have.items() if k not in changed and now.get(k) != u]
    expect = len(cur) + len(add)
    dup = [k for k, n in collections.Counter((day(e["date"]), e["outletId"]) for e in after).items() if n > 1]
    print(f"อ่านกลับ: เพิ่ม {len([x for x in add if x in ok])}/{len(add)} | เปลี่ยนคน "
          f"{len([x for x in ok if (x[0], x[1]) in changed])}/{len(repl)} | แผนเดิมที่หายไป {len(lost)} | ซ้ำ {len(dup)} | "
          f"รวมตอนนี้ {len(after)} รายการ (ควรเป็น {expect})")
    if lost:
        print(f"!! แผนเดิมหายไป {len(lost)} รายการ เช่น {lost[:3]} - แจ้งผู้ใช้ทันที")
    if dup or len(after) != expect:
        print(f"!! จำนวนไม่ตรง/มีรายการซ้ำ เช่น {dup[:3]} - แจ้งผู้ใช้ทันที แล้วลบตัวที่ซ้ำด้วย deploy-delete")
    log(a.account, c.PROJECT_ID, a.cmd, f"job{a.job} {start}..{end}", code,
        f"add={len(add)} replace={len(repl)} ok={len(ok)} lost={len(lost)} dup={len(dup)} total={len(after)}/{expect} "
        f"reply={json.dumps(info, ensure_ascii=False, default=str)[:150]}")
    if len(ok) < len(todo) or lost or dup or len(after) != expect:
        missing = [x for x in todo if x not in ok]
        if missing:
            print(f"!! ไม่สำเร็จ {len(missing)} รายการ เช่น {missing[:3]}")
            gone_old = [r for r in repl if (r[0], r[1], r[2]) in missing]
            if gone_old:
                print("!! ร้านเหล่านี้ลบคนเดิมไปแล้วแต่ลงคนใหม่ไม่สำเร็จ (ตอนนี้ว่าง) - ลงใหม่หรือคืนคนเดิม: "
                      + ", ".join(f"{d} outlet {oid} (เดิม user {old}, ใหม่ user {uid})" for d, oid, uid, old in gone_old))
        sys.exit(2)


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
    print(f"ต้นแบบ {src}: {len(cur)} รายการ -> วันเป้าหมาย {', '.join(map(str, targets))}")
    want = {}
    for t in targets:
        for e in cur:
            want[(t, e["outletId"])] = e["userId"]
    apply_plan(c, s, a, want)


def cmd_file(c, s, a):
    want = {}
    with open(a.file, encoding="utf-8-sig") as f:
        rd = csv.DictReader(f)
        need = {"date", "outletId", "userId"}
        if not need <= set(rd.fieldnames or []):
            c.die(f"ไฟล์ต้องมีคอลัมน์ {sorted(need)} (มี {rd.fieldnames})")
        for i, r in enumerate(rd, 2):
            try:
                k = (day(r["date"]), int(r["outletId"]))
                u = int(r["userId"])
            except (ValueError, TypeError):
                c.die(f"แถว {i} อ่านไม่ได้: {r}")
            if k in want and want[k] != u:
                c.die(f"แถว {i}: ร้าน {k[1]} วัน {k[0]} มีมากกว่า 1 คนในไฟล์")
            want[k] = u
    print(f"ไฟล์ {a.file}: {len(want)} รายการ")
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
    cp.add_argument("--replace", action="store_true", help="ร้านที่มีคนอื่นอยู่แล้ว: ลบคนเดิม (ที่ยังไม่เริ่มงาน) แล้วลงคนใหม่")
    cp.set_defaults(fn=cmd_copy)
    fl = sub.add_parser("deploy-file", help="วางแผนจาก CSV: date, outletId, userId")
    fl.add_argument("--job", type=int, required=True)
    fl.add_argument("--file", required=True)
    fl.add_argument("--yes", action="store_true")
    fl.add_argument("--allow-double", action="store_true", help="ยอมให้คนเดียวมีหลายร้านในวันเดียว")
    fl.add_argument("--replace", action="store_true", help="ร้านที่มีคนอื่นอยู่แล้ว: ลบคนเดิม (ที่ยังไม่เริ่มงาน) แล้วลงคนใหม่")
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
