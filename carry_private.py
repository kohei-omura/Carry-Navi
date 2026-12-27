#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Carry Navi の個人の記録（保有・共通資金）を、非公開リポジトリ fx-navi-private に置くための出し入れ（FX Navi と同じ保管場所）。

  python carry_private.py open / save   … GitHub Actions の最初と最後に使う
段階は private.json の mode: mirror=非公開側が正本・公開側にも写しを残す / only=公開側には置かない
鍵（Secrets の PRIVATE_DATA_TOKEN）が無い間は何もしない＝今までと同じ動き。
鍵があるのに開けない時は PRIVATE_STATE=fail。「保有なし」とは扱わず、2回続いたらLINEとメールで知らせる。
"""
import json, os, shutil, subprocess, sys

ROOT = os.path.dirname(os.path.abspath(__file__))
SHARE, STATE, ALERT = "carry_positions.json", "carry_private.json", "private_alert.json"
LINK_KEYS = ("fx_positions", "fx_risk")                  # carry_status.json の link のうち、FX の建玉から作る分


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def write(path, obj):
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(path + ".tmp", path)


def mode(root=None):
    return "only" if (read(os.path.join(root or ROOT, "private.json")) or {}).get("mode") == "only" else "mirror"


def state():
    """ok / fail / 空（使っていない）。開く手順が動かなかった時・鍵が消えた時は fail に倒す。"""
    s = os.environ.get("PRIVATE_STATE", "")
    if not s and os.environ.get("GITHUB_ACTIONS") == "true" and (os.environ.get("HAS_PRIVATE") == "true" or mode() == "only"):
        return "fail"
    return s


def path(name):
    return os.path.join(os.environ.get("PRIVATE_DIR") or os.path.join(ROOT, "private"), name)


def positions_file(public):
    return path(SHARE) if state() == "ok" else public


def open_store(root, store, checkout):
    if checkout != "success" or not os.path.isdir(os.path.join(store, ".git")):
        return "fail"
    pub, prv = read(os.path.join(root, SHARE)) or {}, read(os.path.join(store, SHARE))
    at = lambda d: (d or {}).get("updated_at") or ""
    if prv is None or at(pub) > at(prv):                 # 初回、または古い画面が公開側へ書いた時は、新しい方を取り込む
        if pub.get("updated_at") or prv is None:
            write(os.path.join(store, SHARE), pub)
    if mode(root) == "only" and pub:
        write(os.path.join(root, SHARE), {})
    return "ok"


def split(status):
    """carry_status.json → (公開してよい分, 個人の分)"""
    pub = dict(status); prv = {"pos_state": pub.pop("pos_state", {}), "link": {}}
    if isinstance(pub.get("link"), dict):
        prv["link"] = {k: v for k, v in pub["link"].items() if k in LINK_KEYS}
        pub["link"] = dict(pub["link"], fx_positions=[], fx_risk=None)
    return pub, prv


def save_status(file, status):
    s = state()
    out = status
    if s:
        pub, prv = split(status)
        if s == "ok":
            write(path(STATE), prv)
        out = dict(pub if mode() == "only" else status, private="on" if s == "ok" else "error")
    with open(file, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)


def prev_state(file):
    """前回の通知の記録。非公開側にあればそちら（無ければ公開側の古い分）。"""
    v = read(path(STATE)) if state() == "ok" else None
    return (v if v is not None else read(file) or {}).get("pos_state") or {}


def merge_fx(fx):
    """FX Navi の status に、非公開側の建玉と合計リスクを足す。"""
    v = read(path("status_private.json")) if (fx and state() == "ok") else None
    return dict(fx, **{k: x for k, x in (v.get("top") or {}).items() if k in ("open_positions", "risk")}) if v else fx


def log(msg):
    """保有や損益が入る通知の本文。公開の実行ログは誰でも読めるので、GitHub の上では出さない。"""
    print("[INFO] 通知を作成（本文は個人の情報を含むため表示しません）" if os.environ.get("GITHUB_ACTIONS") == "true" else msg)


def guard(notify_line, notify_mail, root=None):
    """開けない状態が2回続いたら知らせる（その後は12回ごと）。直ったら1回知らせる。"""
    f = os.path.join(root or ROOT, ALERT); n = int((read(f) or {}).get("n") or 0)
    if state() != "fail":
        if n:
            write(f, {"n": 0})
            if n >= 2:
                notify_line("✅ Carry Navi: 保有の保管場所（非公開）をまた読めるようになりました")
        return
    write(f, {"n": n + 1})
    if (n + 1) % 12 == 2:
        m = ("🚨 Carry Navi: 保有の保管場所（非公開）を読めません\n"
             + ("TP・SL到達の見張りが止まっています。GMOの画面で直接確認してください。\n" if mode(root) == "only" else "今は公開側の写しで見張りを続けています。\n")
             + "鍵（トークン）の期限切れが一番多い原因です。Carry-Navi の Secrets の PRIVATE_DATA_TOKEN を作り直してください")
        notify_line(m); notify_mail("【Carry】🚨 保有の保管場所を読めません", m)


def git(store, *a, check=True):
    return subprocess.run(["git", "-C", store, *a], check=check, capture_output=True, text=True)


def push(store, tries=4):
    """FX Navi の実行や画面と同時に書いても壊れないよう、取り込んでから保存する（重なったら相手を優先）。"""
    git(store, "config", "user.name", "github-actions[bot]"); git(store, "config", "user.email", "github-actions[bot]@users.noreply.github.com")
    git(store, "add", "--", *[n for n in (SHARE, STATE) if os.path.exists(os.path.join(store, n))])      # FX Navi の物には触らない
    if git(store, "diff", "--staged", "--quiet", check=False).returncode == 0:
        return "変更なし"
    git(store, "commit", "-qm", "auto: carry"); br = git(store, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    for _ in range(tries):
        git(store, "fetch", "-q", "origin", br, check=False)
        if git(store, "rebase", "-X", "ours", f"origin/{br}", check=False).returncode:
            git(store, "rebase", "--abort", check=False); git(store, "reset", "-q", "--hard", f"origin/{br}")
            return "画面と重なったため今回は見送り"
        if git(store, "push", "-q", "origin", f"HEAD:{br}", check=False).returncode == 0:
            return "保存"
    return None


def main(cmd):
    store = os.path.join(ROOT, "private")
    if cmd == "open":
        s = open_store(ROOT, store, os.environ.get("CHECKOUT", ""))
        with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as f:
            f.write(f"PRIVATE_STATE={s}\nPRIVATE_DIR={store}\n")
        print(f"[非公開の保管場所] {'使えます' if s == 'ok' else '開けません'}（{mode()}）")
    elif os.environ.get("PRIVATE_STATE") == "ok":
        if mode() == "mirror" and os.path.exists(os.path.join(store, SHARE)):
            shutil.copyfile(os.path.join(store, SHARE), os.path.join(ROOT, SHARE))
        print(f"[非公開の保管場所] {push(store) or '保存できませんでした（次の回にやり直します）'}")


if __name__ == "__main__":
    main(sys.argv[1])
