"""HANDBUILT — gameplay data (PLAYLOG attachments) from the private Discord channel -> encrypted files on the `playlog` branch.

Runs on GitHub Actions (playlog.yml) with the same bot token as the replies sync.
Every new attachment (*.jsonl.gz) is encrypted before it touches this public repo:
  random AES-256 key + IV -> `openssl enc -aes-256-cbc`, and the key + IV wrapped with the RSA public key
  (scripts/playlog_pub.pem, OAEP-SHA256). Only the holder of the private key (the developer's PC) can read them.
Writes into the checked-out branch folder given as argv[1]:
  data/<message id>-<file name>.enc   encrypted file
  data/<message id>-<file name>.key   wrapped key + IV
  index.txt                           one line per file: <message id> <file name> <bytes>
"""
import json, os, shutil, subprocess, sys, tempfile, time, urllib.request, urllib.error, urllib.parse

API = "https://discord.com/api/v10"
TOKEN = os.environ.get("DISCORD_TOKEN", "").strip()
HERE = os.path.dirname(os.path.abspath(__file__))
PUB = os.path.join(HERE, "playlog_pub.pem")


def call(url, raw=False, auth=True):
    for attempt in range(5):
        h = {"User-Agent": "handbuilt-news-playlog (github actions, 1.0)"}
        if auth: h["Authorization"] = "Bot " + TOKEN
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=30) as r:
                b = r.read()
                return b if raw else json.loads(b.decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429:
                try: wait = float(json.loads(e.read().decode("utf-8")).get("retry_after", 2.0))
                except Exception: wait = 2.0
                time.sleep(min(wait + 0.3, 30)); continue
            raise
    raise RuntimeError("rate limited")


def encrypt(data, out_enc, out_key):
    key = os.urandom(32); iv = os.urandom(16)
    p = subprocess.run(["openssl", "enc", "-aes-256-cbc", "-K", key.hex(), "-iv", iv.hex()], input=data, capture_output=True, check=True)
    open(out_enc, "wb").write(p.stdout)
    p = subprocess.run(["openssl", "pkeyutl", "-encrypt", "-pubin", "-inkey", PUB, "-pkeyopt", "rsa_padding_mode:oaep", "-pkeyopt", "rsa_oaep_md:sha256"],
                       input=key + iv, capture_output=True, check=True)
    open(out_key, "wb").write(p.stdout)


def pull(out):
    cfg = json.load(open(os.path.join(HERE, "..", "sync.json"), encoding="utf-8"))
    ch = cfg.get("playlog_channel", "")
    if not ch: print("sync.json has no playlog_channel"); return 1
    os.makedirs(os.path.join(out, "data"), exist_ok=True)
    idx = os.path.join(out, "index.txt")
    have = set(); after = "0"
    if os.path.exists(idx):
        for l in open(idx, encoding="utf-8"):
            w = l.split()
            if len(w) >= 2:
                have.add(w[0] + "-" + w[1])
                if int(w[0]) > int(after): after = w[0]
    st = os.path.join(out, "state.json")
    if os.path.exists(st):
        a = json.load(open(st, encoding="utf-8")).get("after", "0")
        if int(a) > int(after): after = a
    got = 0; lines = []
    for page in range(200):
        msgs = call("%s/channels/%s/messages?%s" % (API, ch, urllib.parse.urlencode({"limit": 100, "after": after})))
        if not msgs: break
        msgs.sort(key=lambda m: int(m["id"]))
        for m in msgs:
            if int(m["id"]) > int(after): after = m["id"]
            if not (m.get("content") or "").startswith("PLAYLOG"): continue
            for a in m.get("attachments", []):
                fn = a.get("filename", "")
                if not fn.endswith(".jsonl.gz"): continue
                name = m["id"] + "-" + fn
                if name in have: continue
                data = call(a["url"], raw=True, auth=False)
                encrypt(data, os.path.join(out, "data", name + ".enc"), os.path.join(out, "data", name + ".key"))
                lines.append("%s %s %d\n" % (m["id"], fn, len(data))); have.add(name); got += 1
        if len(msgs) < 100: break
    if lines:
        with open(idx, "a", encoding="utf-8") as f: f.writelines(lines)
    was = json.load(open(st, encoding="utf-8")).get("after", "0") if os.path.exists(st) else "0"
    if after != was: json.dump({"after": after, "at": time.strftime("%Y-%m-%d %H:%M:%S")}, open(st, "w", encoding="utf-8"))   # 새 글이 없으면 그대로 — 빈 기록을 안 남긴다
    print("new files: %d, last message %s" % (got, after))
    return 0


def git(*a, cwd=None):
    return subprocess.run(["git"] + list(a), cwd=cwd, check=True, capture_output=True, text=True).stdout


def hourly():
    """sync_replies.py 가 부를 때마다 playlog 가지를 받아 새 파일을 더해 올린다.
    (12-24) 전엔 「정각~10분에 불렸을 때만」 이었는데 GitHub 예약 실행이 하루 네댓 번, 아무 분에나 돌아서 거의 안 걸렸다 — 12-22 뒤로 기록이 안 모였다"""
    if not TOKEN: return
    repo = os.path.abspath(os.path.join(HERE, ".."))
    wt = os.path.join(tempfile.gettempdir(), "playlog-wt")
    if os.path.exists(wt): shutil.rmtree(wt, ignore_errors=True)
    subprocess.run(["git", "worktree", "prune"], cwd=os.path.abspath(os.path.join(HERE, "..")), capture_output=True)
    git("config", "user.name", "handbuilt-replies-bot", cwd=repo)
    git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com", cwd=repo)
    has = subprocess.run(["git", "ls-remote", "--exit-code", "--heads", "origin", "playlog"], cwd=repo, capture_output=True).returncode == 0
    if has:
        git("fetch", "--depth", "1", "origin", "playlog", cwd=repo)
        git("worktree", "add", "--detach", wt, "FETCH_HEAD", cwd=repo)
        git("switch", "-C", "playlog", cwd=wt)
    else:
        git("worktree", "add", "--detach", wt, cwd=repo)
        git("branch", "-D", "playlog", cwd=repo) if subprocess.run(["git", "rev-parse", "--verify", "-q", "playlog"], cwd=repo, capture_output=True).returncode == 0 else None
        git("switch", "--orphan", "playlog", cwd=wt)
        open(os.path.join(wt, "README.md"), "w").write("Encrypted gameplay data for HANDBUILT. Only the developer's private key can read it.\n")
        git("add", "README.md", cwd=wt); git("commit", "-m", "playlog branch", cwd=wt)
    pull(wt)
    git("add", "-A", cwd=wt)
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=wt).returncode != 0:
        git("commit", "-m", "playlog (encrypted)", cwd=wt)
        git("push", "origin", "playlog", cwd=wt)
        print("playlog pushed")
    git("worktree", "remove", "--force", wt, cwd=repo)


if __name__ == "__main__":
    if not TOKEN: print("DISCORD_TOKEN is not set"); sys.exit(1)
    if len(sys.argv) > 1: sys.exit(pull(sys.argv[1]))
    os.environ["PLAYLOG_FORCE"] = "1"; hourly()
