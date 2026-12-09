#!/usr/bin/env python3
"""
cloudviu-team : เพิ่ม / ถอด / เปลี่ยน role คนในทีมของ CloudViu (ทีมเดียวหรือหลายทีม)
ใช้ login / บัญชีของ cloudviu-connector (โฟลเดอร์ข้างกัน)

  python cloudviu_team.py --account <บัญชี> --org <project> team-list
  python cloudviu_team.py --account <บัญชี> --org <project> team-members --team <id>
  python cloudviu_team.py --account <บัญชี> --org <project> team-add    --teams <id>... --users <userId>... [--role supervisor] [--yes]
  python cloudviu_team.py --account <บัญชี> --org <project> team-remove --teams <id>... --users <userId>... [--yes]
  python cloudviu_team.py --account <บัญชี> --org <project> team-role   --teams <id>... --users <userId>... --role member|supervisor [--yes]

1 คนอยู่ได้ทีมเดียวต่อโปรเจกต์ (ทดสอบจริง 9 ธ.ค. 2026): เพิ่มเข้าทีมใหม่ = ถูกย้ายออกจากทีมเดิม
และ role กลับเป็น member - team-add จึงรับทีละทีม และต้องใส่ --move ถ้าจะย้ายคนข้ามทีม
ระบบรับ "รายชื่อทั้งทีม" ทุกครั้ง (ส่งไม่ครบ = คนที่ขาดหลุดจากทีม) สคริปต์จึงอ่านสมาชิกล่าสุดก่อนทุกครั้ง
แล้วส่ง สมาชิกเดิม +/- คนที่ขอ และอ่านกลับว่าคนเดิมยังอยู่ครบ (role เดิมไม่เปลี่ยน)
dry-run เป็นค่าเริ่มต้น ต้องใส่ --yes ถึงจะเขียนจริง / log ที่ ~/.cloudviu/logs/team_log.csv
ไม่ print ชื่อ/เบอร์พนักงาน ใช้ userId / projectCode
หมายเหตุ: เป็น API ภายในของ CloudViu ไม่ใช่ API ทางการ อาจเปลี่ยนได้ทุกเมื่อ
"""
import argparse
import collections
import csv
import datetime as dt
import gzip
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
CONNECTOR_DIR = os.environ.get("CLOUDVIU_CONNECTOR_DIR") or os.path.abspath(os.path.join(HERE, "..", "..", "cloudviu-connector", "scripts"))
HOME = os.environ.get("CLOUDVIU_HOME") or os.path.join(os.path.expanduser("~"), ".cloudviu")
LOG_PATH = os.path.join(HOME, "logs", "team_log.csv")
ROLES = ("member", "supervisor")


def connector(account, org):
    if not os.path.isfile(os.path.join(CONNECTOR_DIR, "cloudviu.py")):
        sys.exit(f"ERROR: ไม่พบ cloudviu-connector ที่ {CONNECTOR_DIR}")
    sys.path.insert(0, CONNECTOR_DIR)
    legacy = account.startswith("project:")
    flag = ["--project", account[8:]] if legacy else ["--account", account]
    saved, sys.argv = sys.argv, ["cloudviu.py", *flag, "--org", str(org)]
    try:
        import cloudviu
    finally:
        sys.argv = saved
    return cloudviu


def send(s, method, url, fields):
    req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode(), method=method)
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        r = s.opener.open(req, timeout=60)
        code, h, raw = r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        code, h, raw = e.code, e.headers, e.read()
    if h.get("Content-Encoding") == "gzip":
        raw = gzip.decompress(raw)
    return code, raw.decode("utf-8", "replace")


def reply(c, text):
    try:
        d = c.decode_turbo(text)
    except ValueError:
        return text[:200]
    return json.dumps(d, ensure_ascii=False, default=str)[:200]


def log(account, org, action, target, code, note):
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    new = not os.path.exists(LOG_PATH)
    with open(LOG_PATH, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["time", "account", "org", "action", "target", "http", "note"])
        w.writerow([dt.datetime.now().isoformat(timespec="seconds"), account, org, action, target, code, note])


def get_team(c, s, tid):
    """ทีม + สมาชิก {userId: role} - อ่านไม่ได้ = หยุด"""
    d = c.decode_turbo(s.get(f"{c.BASE}/teams/{tid}.data")[2])
    data = (d.get("routes/_app.teams.$id") or {}).get("data") or {}
    team = data.get("team")
    if not team:
        c.die(f"อ่านทีม {tid} ไม่ได้ (ไม่มีสิทธิ์ หรือทีมไม่อยู่ในโปรเจกต์ที่เลือก) - {str(data.get('error', {}).get('message', ''))[:80]}")
    return team, {m["userId"]: m.get("role") for m in team.get("members") or []}


def addable_users(c, s, tid):
    d = c.decode_turbo(s.get(f"{c.BASE}/teams/{tid}/edit.data")[2])
    users = (((d.get("routes/_app.teams.$id.edit") or {}).get("data") or {}).get("users") or {}).get("items") or []
    return {u["id"]: u for u in users}


def who(u):
    return f"user {u.get('id')} {u.get('projectCode') or ''} ({u.get('status') or '-'})" if u else "-"


# ------------------------------------------------------------------ read
def cmd_list(c, s, a):
    teams = c.fetch_json(s, "/teams", "routes/_app.teams._index", {"page": 1, "limit": 500}).get("teams") or []
    print(f"ทีมในโปรเจกต์ {c.PROJECT_ID}: {len(teams)}")
    for t in teams:
        try:
            _, mem = get_team(c, s, t["id"])
            info = f"{len(mem)} คน {dict(collections.Counter(mem.values()))}"
        except SystemExit:
            info = "อ่านสมาชิกไม่ได้"
        print(f"  team {t['id']:>6} | {str(t.get('name'))[:36]:<36} | {info}")


def cmd_members(c, s, a):
    team, mem = get_team(c, s, a.team)
    users = addable_users(c, s, a.team)
    print(f"team {a.team} {team.get('name')} (project {team.get('projectId')}): {len(mem)} คน")
    for uid, role in sorted(mem.items(), key=lambda kv: (kv[1] != "supervisor", kv[0])):
        print(f"  {role:<10} {who(users.get(uid) or {'id': uid})}")
    print(f"คนในโปรเจกต์ที่เพิ่มเข้าทีมได้: {len(users)}")


def cmd_unassigned(c, s, a):
    """คนในโปรเจกต์ที่ยังไม่อยู่ทีมไหนเลย"""
    teams = c.fetch_json(s, "/teams", "routes/_app.teams._index", {"page": 1, "limit": 500}).get("teams") or []
    if not teams:
        c.die("โปรเจกต์นี้ยังไม่มีทีม - อ่านรายชื่อคนจากหน้า Edit ทีมไม่ได้")
    users = addable_users(c, s, teams[0]["id"])
    where = membership(c, s)
    rows = [u for uid, u in sorted(users.items()) if uid not in where]
    if not a.all_status:
        rows = [u for u in rows if u.get("status") == "active"]
    print(f"โปรเจกต์ {c.PROJECT_ID}: คนทั้งหมด {len(users)} | อยู่ในทีมแล้ว {sum(1 for u in users if u in where)} "
          f"| ยังไม่อยู่ทีมไหน{'' if a.all_status else ' (เฉพาะ active)'} {len(rows)}")
    print(f"  สถานะของคนที่ยังไม่มีทีม (ทุกสถานะ): {dict(collections.Counter(u.get('status') for uid, u in users.items() if uid not in where))}")
    for u in rows:
        print(f"  {who(u)}")
    if a.out:
        with open(a.out, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["userId", "projectCode", "status", "role", "approvedAt"])
            for u in rows:
                w.writerow([u.get("id"), u.get("projectCode"), u.get("status"), u.get("role"), (u.get("approvedAt") or "")[:10]])
        print(f"บันทึก {len(rows)} แถว -> {a.out} (ไม่มีชื่อ/เบอร์)")


# ------------------------------------------------------------------ write
def patch_members(c, s, a, tid, team, userids):
    return send(s, "PATCH", f"{c.BASE}/teams/{tid}/edit.data",
                {"data": json.dumps({"name": team.get("name") or "", "userIds": userids})})


def set_roles(c, s, tid, entries):
    return send(s, "POST", f"{c.BASE}/teams/{tid}/edit.data",
                {"data": json.dumps({"entries": entries}), "action": "updateMemberRole"})


def membership(c, s):
    """{userId: (teamId, role)} ของทุกทีมในโปรเจกต์ - CloudViu ให้ 1 คนอยู่ได้ 1 ทีมต่อโปรเจกต์"""
    out = {}
    for t in c.fetch_json(s, "/teams", "routes/_app.teams._index", {"page": 1, "limit": 500}).get("teams") or []:
        try:
            _, mem = get_team(c, s, t["id"])
        except SystemExit:
            continue
        for u, r in mem.items():
            out[u] = (t["id"], r)
    return out


def change(c, s, a, mode):
    targets = [int(x) for x in a.users]
    team_ids = [int(t) for t in a.teams]
    moves = {}  # userId -> (old team, old role)
    if mode == "add":
        if len(team_ids) > 1:
            c.die("1 คนอยู่ได้ทีมเดียวต่อโปรเจกต์ (เพิ่มเข้าทีมใหม่ = ถูกย้ายออกจากทีมเดิม) - เพิ่มทีละทีม")
        where = membership(c, s)
        moves = {u: where[u] for u in targets if u in where and where[u][0] != team_ids[0]}
        if moves:
            print("!! คนเหล่านี้อยู่ทีมอื่นอยู่แล้ว - ถ้าเพิ่ม จะถูกย้ายออกจากทีมเดิม (role กลับเป็น member):")
            for u, (ot, orole) in moves.items():
                print(f"   user {u}: อยู่ team {ot} ({orole})")
            if a.yes and not a.move:
                c.die("ใส่ --move ถ้าตั้งใจย้ายคนข้ามทีม - ยังไม่ได้เขียนอะไร")
    plans = []
    for tid in team_ids:
        team, mem = get_team(c, s, tid)
        users = addable_users(c, s, tid)
        if mode == "add":
            bad = [u for u in targets if u not in users]
            if bad:
                c.die(f"team {tid}: user {bad} ไม่อยู่ในรายชื่อที่เพิ่มเข้าทีมได้ (คนในโปรเจกต์) - ไม่ทำอะไร")
            todo = [u for u in targets if u not in mem]
            after = list(mem) + todo
            roles_after = {u: mem[u] for u in mem}
            roles_after.update({u: "member" for u in todo})
            role_fix = [u for u in targets if a.role and roles_after.get(u) != a.role]
        elif mode == "remove":
            todo = [u for u in targets if u in mem]
            after = [u for u in mem if u not in targets]
            if mem and not after and not a.allow_empty:
                c.die(f"team {tid}: จะถอดออกทุกคน - ใส่ --allow-empty ถ้าตั้งใจ")
            roles_after = {u: r for u, r in mem.items() if u in after}
            role_fix = []
        else:  # role
            missing = [u for u in targets if u not in mem]
            if missing:
                c.die(f"team {tid}: user {missing} ไม่ได้อยู่ในทีม - เพิ่มก่อนด้วย team-add")
            todo = []
            after = list(mem)
            roles_after = dict(mem)
            role_fix = [u for u in targets if mem[u] != a.role]
        for u in role_fix:
            roles_after[u] = a.role
        plans.append(dict(tid=tid, team=team, mem=mem, users=users, todo=todo, after=after, role_fix=role_fix, roles_after=roles_after))
        verb = {"add": "เพิ่ม", "remove": "ถอด", "role": "เปลี่ยน role"}[mode]
        print(f"team {tid} {team.get('name')}: เดิม {len(mem)} คน {dict(collections.Counter(mem.values()))} -> หลังทำ {len(after)} คน")
        for u in todo:
            print(f"  {'+' if mode == 'add' else '-'} {verb} {who(users.get(u) or {'id': u})}")
        for u in role_fix:
            print(f"  ~ role {who(users.get(u) or {'id': u})}: {mem.get(u, 'member')} -> {a.role}")
        skip = [u for u in targets if u not in todo and u not in role_fix]
        if skip:
            print(f"  (ไม่ต้องทำ: {skip} {'อยู่ในทีมแล้ว' if mode == 'add' else 'ไม่ได้อยู่ในทีม' if mode == 'remove' else 'role นี้อยู่แล้ว'})")
    if not any(p["todo"] or p["role_fix"] for p in plans):
        print("ไม่มีอะไรต้องเปลี่ยน")
        return
    if not a.yes:
        print("dry-run (ยังไม่ได้เขียนอะไร) - ตรวจรายการแล้วใส่ --yes เพื่อทำจริง")
        return
    failed = False
    for p in plans:
        tid = p["tid"]
        if p["todo"]:
            code, text = patch_members(c, s, a, tid, p["team"], p["after"])
            log(a.account, c.PROJECT_ID, f"team-{mode}", f"team{tid} users{p['todo']}", code, reply(c, text))
            if code >= 400:
                print(f"!! team {tid}: HTTP {code} {reply(c, text)}")
        if p["role_fix"]:
            code, text = set_roles(c, s, tid, [{"userId": u, "role": a.role} for u in p["role_fix"]])
            log(a.account, c.PROJECT_ID, "team-role", f"team{tid} users{p['role_fix']} -> {a.role}", code, reply(c, text))
            if code >= 400:
                print(f"!! team {tid}: role HTTP {code} {reply(c, text)}")
        _, now = get_team(c, s, tid)
        want = p["roles_after"]
        miss = [u for u in want if u not in now]
        extra = [u for u in now if u not in want]
        role_diff = [u for u in want if u in now and now[u] != want[u]]
        ok = not (miss or extra or role_diff)
        print(f"อ่านกลับ team {tid}: {len(now)} คน (ควรเป็น {len(want)}) | ขาด {miss} | เกิน {extra} | role ไม่ตรง {role_diff} "
              f"-> {'ตรงกับที่ตั้งใจ' if ok else '!! ไม่ตรง'}")
        if not ok:
            failed = True
            lost = [u for u in miss if u in p["mem"]]
            if lost:
                print(f"!! คนเดิมหลุดจากทีม {lost} - แจ้งผู้ใช้ทันที (เพิ่มคืนด้วย team-add)")
    # ทีมเดิมของคนที่ถูกย้าย: ต้องเสียไปแค่คนที่ย้าย
    for ot in sorted({t for t, _ in moves.values()}):
        _, now = get_team(c, s, ot)
        still = [u for u, (t, _) in moves.items() if t == ot and u in now]
        print(f"อ่านกลับ team {ot} (ทีมเดิม): {len(now)} คน | คนที่ย้ายออกแล้ว: {[u for u, (t, _) in moves.items() if t == ot and u not in now]}"
              f"{' | !! ยังอยู่ ' + str(still) if still else ''}")
    if failed:
        sys.exit(2)


def main():
    ap = argparse.ArgumentParser(description="CloudViu ทีม: เพิ่ม/ถอด/เปลี่ยน role")
    ap.add_argument("--account", help="บัญชี (~/.cloudviu/accounts/<ชื่อ>.json)")
    ap.add_argument("--project", help="บัญชีแบบเก่า (skill cloudviu-<project>)")
    ap.add_argument("--org", type=int, required=True)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("team-list", help="ทีมทั้งหมดในโปรเจกต์ + จำนวนคน").set_defaults(fn=cmd_list)
    m = sub.add_parser("team-members", help="สมาชิกของทีม (userId / projectCode / role)")
    m.add_argument("--team", type=int, required=True)
    m.set_defaults(fn=cmd_members)
    un = sub.add_parser("team-unassigned", help="คนในโปรเจกต์ที่ยังไม่อยู่ทีมไหนเลย")
    un.add_argument("--all-status", action="store_true", help="รวมคนที่ไม่ active ด้วย")
    un.add_argument("--out", help="บันทึกเป็น CSV")
    un.set_defaults(fn=cmd_unassigned)
    for name, mode, hlp in (("team-add", "add", "เพิ่มคนเข้าทีม (หลายทีมพร้อมกันได้)"),
                            ("team-remove", "remove", "ถอดคนออกจากทีม"),
                            ("team-role", "role", "เปลี่ยน role ของคนในทีม")):
        p = sub.add_parser(name, help=hlp)
        p.add_argument("--teams", nargs="+", required=True)
        p.add_argument("--users", nargs="+", required=True, help="userId")
        p.add_argument("--role", choices=ROLES, required=(mode == "role"),
                       help="role หลังเพิ่ม (ค่าเริ่มต้น member)" if mode == "add" else None)
        if mode == "remove":
            p.add_argument("--allow-empty", action="store_true", help="ยอมให้ทีมว่าง (ถอดออกทุกคน)")
        if mode == "add":
            p.add_argument("--move", action="store_true", help="ยอมย้ายคนที่อยู่ทีมอื่นมาทีมนี้")
        p.add_argument("--yes", action="store_true")
        p.set_defaults(fn=lambda c, s, a, _m=mode: change(c, s, a, _m))
    a = ap.parse_args()
    if not hasattr(a, "role"):
        a.role = None
    if not hasattr(a, "allow_empty"):
        a.allow_empty = False
    if not hasattr(a, "move"):
        a.move = False
    if bool(a.account) == bool(a.project):
        ap.error("ใส่ --account หรือ --project อย่างใดอย่างหนึ่ง")
    if a.project:
        a.account = "project:" + a.project
    c = connector(a.account, a.org)
    s = c.login()
    a.fn(c, s, a)


if __name__ == "__main__":
    main()
