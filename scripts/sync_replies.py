"""HANDBUILT — Discord forum replies -> replies.json (runs on GitHub Actions every 10 minutes).

For every thread in the configured forum channels (bug reports, feedback):
  * finds the report number (HB-/HI-/HP-MMDD-XXXX) in the thread title or in the first (webhook) message
  * takes the latest message written by a developer (sync.json "devs") as the reply text
  * takes the status from the forum post tag (✅ 수정 완료 Fixed …) or from a developer's reaction on the
    first message:  👀 seen · 🔧 working · ✅ fixed — the stronger of the two wins
Only developer messages are copied. Player messages are never written to this public repo.
Entries added by hand to replies.json (no "src") are kept as they are.
"""
import json, os, re, sys, time, urllib.request, urllib.error, urllib.parse

API = "https://discord.com/api/v10"
TOKEN = os.environ.get("DISCORD_TOKEN", "").strip()
CODE = re.compile(r"\bH[BIP]-\d{4}-[0-9A-F]{4}\b")
STATES = [("✅", "fixed"), ("🔧", "working"), ("👀", "seen")]   # strongest first
RANK = {"": 0, "seen": 1, "working": 2, "fixed": 3}
# forum post tags — by emoji first, then by words in the tag name (ko / en / others)
TAG_WORDS = [
    ("fixed",   ("fixed", "resolved", "done", "완료", "해결", "수정됨", "corrig", "behoben", "исправ", "已修复", "naprawion", "corregid", "corrigid")),
    ("working", ("working", "in progress", "progress", "진행", "처리 중", "수정 중", "작업 중", "en cours", "в работе", "处理中")),
    ("seen",    ("seen", "checking", "investigat", "confirmed", "확인", "검토", "접수")),
]

def tag_state(tag):
    emo = (tag.get("emoji_name") or "").strip()
    for e, st in STATES:
        if emo == e: return st
    name = (tag.get("name") or "").lower()
    for st, words in TAG_WORDS:
        if any(w in name for w in words): return st
    return ""

def call(path, params=None):
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    for attempt in range(5):
        req = urllib.request.Request(url, headers={"Authorization": "Bot " + TOKEN, "User-Agent": "handbuilt-news-sync (github actions, 1.0)"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429:
                wait = 1.0
                try: wait = float(json.loads(e.read().decode("utf-8")).get("retry_after", 1.0))
                except Exception: pass
                time.sleep(wait + 0.2); continue
            if e.code in (401, 403, 404):
                print(f"  ! {e.code} on {path} — check the bot is in the server and can see this channel"); return None
            raise
    return None

def threads(guild, channel):
    out = {}
    act = call(f"/guilds/{guild}/threads/active") or {}
    for t in act.get("threads", []):
        if t.get("parent_id") == channel: out[t["id"]] = t
    before = None
    for _ in range(5):   # up to 500 archived threads
        p = {"limit": 100}
        if before: p["before"] = before
        arc = call(f"/channels/{channel}/threads/archived/public", p) or {}
        lst = arc.get("threads", [])
        for t in lst: out[t["id"]] = t
        if not arc.get("has_more") or not lst: break
        before = lst[-1].get("thread_metadata", {}).get("archive_timestamp")
    return list(out.values())

def texts(msg):
    yield msg.get("content") or ""
    for e in msg.get("embeds") or []:
        for k in ("title", "description"): yield e.get(k) or ""
        yield (e.get("footer") or {}).get("text") or ""
        for f in e.get("fields") or []: yield (f.get("name") or "") + " " + (f.get("value") or "")

def clean(s):
    s = re.sub(r"<@[!&]?\d+>", "", s)            # mentions
    s = re.sub(r"<a?:\w+:\d+>", "", s)           # custom emoji
    s = re.sub(r"(\*\*|__|~~|`)", "", s)         # markdown marks
    s = re.sub(r"^\s*>\s?", "", s, flags=re.M)   # quotes
    s = re.sub(r"[ \t]{2,}", " ", s)              # spaces left by removed mentions
    return s.strip()[:1500]

def main():
    if not TOKEN: print("DISCORD_TOKEN is not set"); return 1
    cfg = json.load(open("sync.json", encoding="utf-8"))
    guild, chans, devs = str(cfg["guild"]), [str(c) for c in cfg["channels"]], set(str(d) for d in cfg["devs"])
    path = "replies.json"
    data = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {"items": []}
    items = {i["id"].upper(): i for i in data.get("items", []) if i.get("id")}
    found = 0
    for ch in chans:
        ts = threads(guild, ch)
        chan = call(f"/channels/{ch}") or {}
        tags = {str(tg.get("id")): tag_state(tg) for tg in chan.get("available_tags") or []}
        print(f"channel {ch}: {len(ts)} threads, tags " + ", ".join(f"{tg.get('name')}={tags[str(tg.get('id'))] or '-'}" for tg in chan.get("available_tags") or []))
        for t in ts:
            msgs = call(f"/channels/{t['id']}/messages", {"limit": 100}) or []
            msgs.sort(key=lambda m: m["id"])
            if not msgs: continue
            first = msgs[0]
            code = None
            for s in [t.get("name") or ""] + [x for m in msgs[:2] for x in texts(m)]:
                m = CODE.search(s)
                if m: code = m.group(0); break
            if not code: continue
            reply, rdate = "", ""
            for m in reversed(msgs):
                if (m.get("author") or {}).get("id") in devs and not m.get("webhook_id"):
                    reply = clean(m.get("content") or "")
                    if reply: rdate = m.get("timestamp", "")[5:10].replace("-", "."); break
            state = ""
            for tid in t.get("applied_tags") or []:
                st = tags.get(str(tid), "")
                if RANK[st] > RANK[state]: state = st
            names = [(r.get("emoji") or {}).get("name") for r in first.get("reactions") or []]
            for emo, st in STATES:
                if emo not in names or RANK[st] <= RANK[state]: continue
                users = call(f"/channels/{t['id']}/messages/{first['id']}/reactions/{urllib.parse.quote(emo)}", {"limit": 100}) or []
                if any(u.get("id") in devs for u in users): state = st; break
            if not reply and not state: continue
            old = items.get(code)
            if old is not None and not old.get("src"):
                continue   # written by hand — leave it
            items[code] = {"id": code, "state": state, "date": rdate or time.strftime("%m.%d"), "ver": (old or {}).get("ver", ""), "reply": reply, "src": "discord"}
            found += 1
    data["items"] = sorted(items.values(), key=lambda i: i["id"])
    new = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    old = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
    if new != old:
        open(path, "w", encoding="utf-8").write(new)
        print(f"replies.json updated ({found} from Discord)")
    else:
        print(f"no change ({found} from Discord)")
    return 0

def playlog():
    """(12-18) 게임 플레이 기록 — 비공개 채널의 PLAYLOG 파일을 암호를 걸어 playlog 가지에(scripts/pull_playlog.py · 한 시간에 한 번). 답장 동기화와 따로 — 실패해도 답장엔 영향 없다"""
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import pull_playlog
        pull_playlog.hourly()
    except Exception as e:
        print("playlog pull failed:", e)

if __name__ == "__main__":
    rc = main()
    playlog()
    sys.exit(rc)
