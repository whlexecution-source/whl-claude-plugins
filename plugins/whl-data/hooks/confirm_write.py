"""PreToolUse hook: a CloudViu write command (script + --yes) always asks the user first.

Reads the tool call as JSON on stdin. If the shell command runs one of the whl-data write scripts with --yes,
prints a permissionDecision "ask" so Claude Code shows its permission prompt, whatever the permission mode.
Anything else: prints nothing, exit 0 (no effect). Never blocks on its own errors.
"""
import json
import re
import sys

WRITE_SCRIPT = re.compile(r"cloudviu_(deploy|qr|team|form|product)\.py", re.I)
# the script name, then --yes later in the same command (so "grep -- --yes cloudviu_form.py" does not match)
WRITE_YES = re.compile(r"cloudviu_(deploy|qr|team|form|product)\.py\b.*?(?<![\w-])--yes(?![\w-])", re.I | re.S)
CHAIN = re.compile(r"&&|\|\||;|\||\n")


def main():
    try:
        call = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace") or "{}")
    except ValueError:
        return
    cmd = (call.get("tool_input") or {}).get("command") or ""
    if not WRITE_YES.search(cmd):
        return
    sub = re.search(r"\b(deploy-[a-z]+|qr-[a-z]+|team-[a-z]+|sku-[a-z]+|product-[a-z]+)\b", cmd)
    org = re.search(r"--org[ =](\S+)", cmd)
    acct = re.search(r"--(?:account|project)[ =](\S+)", cmd)
    reason = ("CloudViu: คำสั่งนี้แก้ข้อมูลจริง - "
              f"{sub.group(1) if sub else 'write'}"
              f"{' บัญชี ' + acct.group(1) if acct else ''}"
              f"{' โปรเจกต์ ' + org.group(1) if org else ''}"
              " - ตรวจว่าตรงกับรายการที่ทวนในแชทแล้วค่อยกดอนุญาต")
    if len(WRITE_SCRIPT.findall(cmd)) > 1 or CHAIN.search(cmd):
        reason += " (มีหลายคำสั่งต่อกัน: ควรให้รันทีละคำสั่ง)"
    out = {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                  "permissionDecision": "ask",
                                  "permissionDecisionReason": reason}}
    sys.stdout.write(json.dumps(out, ensure_ascii=True))


if __name__ == "__main__":
    try:
        main()
    except Exception:  # a broken hook must not stop the user's work
        pass
