# -*- coding: utf-8 -*-
"""個人の記録を非公開リポジトリに置く仕組み（carry_private.py）のテスト。本物の git で一連の流れを回す。通信・通知はしない。"""
import json, os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import carry_link as L, carry_private as P, carry_signal as C

Q = {"sym": "MXN_JPY", "entry": 8.40, "lot": 1, "date": "2026-11-01", "tp": 8.60, "sl": 8.30}
G = lambda *a, cwd=None: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *a], cwd=cwd, check=True, capture_output=True, text=True)


class Private(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d, True)
        self.root, self.store, bare, self.app = (os.path.join(self.d, x) for x in ("root", "root/private", "r.git", "app"))
        os.makedirs(self.root); G("init", "-q", "--bare", "-b", "main", bare); G("clone", "-q", bare, self.app); self.bare = bare
        self.put(self.app, "positions.json", {"positions": [1]}); G("checkout", "-q", "-B", "main", cwd=self.app); self.send()
        self.mode("mirror"); self.put(self.root, P.SHARE, {"positions": [Q], "updated_at": "2026-12-27 10:00 JST"})

    def put(self, d, n, o):
        with open(os.path.join(d, n), "w", encoding="utf-8") as f:
            json.dump(o, f)

    def mode(self, m):
        self.put(self.root, "private.json", {"mode": m})

    def send(self):
        G("add", "-A", cwd=self.app); G("commit", "-qm", "x", cwd=self.app); G("push", "-q", "origin", "main", cwd=self.app)

    def get(self, n, d=None):
        return P.read(os.path.join(d or self.store, n))

    def cycle(self, bid, ok=True):
        shutil.rmtree(self.store, True)
        if ok:
            G("clone", "-q", self.bare, self.store)
        s = P.open_store(self.root, self.store, "success" if ok else "failure"); sf = os.path.join(self.root, "carry_status.json"); sent = []
        with mock.patch.dict(os.environ, {"PRIVATE_STATE": s, "PRIVATE_DIR": self.store}), mock.patch.object(P, "ROOT", self.root):
            P.guard(sent.append, lambda *a: None, self.root)
            m, st = C.check_positions(C.load_positions(P.positions_file(os.path.join(self.root, P.SHARE))), {"MXN_JPY": {"bid": bid}}, P.prev_state(sf), True, "n")
            P.save_status(sf, {"pairs": [], "link": {"yen": 1, "fx_positions": [{"entry": 1}], "fx_risk": {"open_yen": 5}}, "pos_state": st})
            if s == "ok":
                if P.mode(self.root) == "mirror":
                    shutil.copyfile(os.path.join(self.store, P.SHARE), os.path.join(self.root, P.SHARE))
                self.assertIsNotNone(P.push(self.store))
        return m, sent

    def test_mirror_then_only(self):
        m, _ = self.cycle(8.62)
        self.assertEqual(len(m), 1); self.assertEqual(self.get(P.SHARE)["positions"], [Q]); self.assertEqual(self.get("positions.json"), {"positions": [1]}, "FX側の物に触らない")
        self.assertEqual(self.get("carry_status.json", self.root)["private"], "on")
        self.assertEqual(self.cycle(8.63)[0], [], "切り替えても同じTP到達を2回送らない")
        self.mode("only"); self.assertEqual(self.cycle(8.64)[0], [])
        s = json.dumps(self.get("carry_status.json", self.root)); self.assertNotIn("pos_state", s); self.assertNotIn("open_yen", s); self.assertNotIn("8.4", s)
        self.assertEqual(self.get(P.SHARE, self.root), {}, "公開側の保有は空になる"); self.assertEqual(self.get(P.SHARE)["positions"], [Q])
        G("pull", "-q", cwd=self.app); self.put(self.app, P.SHARE, {"positions": [dict(Q, tp=8.61)], "updated_at": "2026-12-28 10:00 JST"}); self.send()
        self.assertEqual(len(self.cycle(8.64)[0]), 1, "画面が非公開側へ保存した変更で見張る")

    def test_old_screen_newer_public_copy_is_taken(self):
        self.cycle(8.4); self.put(self.root, P.SHARE, {"positions": [], "updated_at": "2026-12-28 09:00 JST"}); self.cycle(8.4)
        self.assertEqual(self.get(P.SHARE)["positions"], [])

    def test_unreadable_store_warns_and_keeps_watching(self):
        self.cycle(8.4)
        m, sent = self.cycle(8.62, ok=False); self.assertEqual((len(m), sent), (1, []), "mirror の間は公開側の写しで見張る。1回目は知らせない")
        self.assertEqual(self.get("carry_status.json", self.root)["private"], "error")
        self.assertIn("🚨", self.cycle(8.4, ok=False)[1][0]); self.assertEqual(self.cycle(8.4, ok=False)[1], [])
        self.assertIn("✅", self.cycle(8.4)[1][0])

    def test_fx_positions_come_from_the_private_side(self):
        self.put(self.app, "status_private.json", {"top": {"open_positions": [{"symbol": "USD_JPY", "side": "long", "lot": 1000}], "risk": {"open_yen": 9}, "margin": {"pct": 1}}}); self.send()
        G("clone", "-q", self.bare, self.store)
        with mock.patch.dict(os.environ, {"PRIVATE_STATE": "ok", "PRIVATE_DIR": self.store}):
            fx = P.merge_fx({"open_positions": [], "mode": "mtf"})
        self.assertEqual(len(L.fx_positions(fx)), 1); self.assertEqual((fx["risk"]["open_yen"], fx["mode"]), (9, "mtf")); self.assertIsNone(P.merge_fx(None))

    def test_without_key_nothing_changes(self):
        sf = os.path.join(self.root, "s.json"); st = {"link": {"fx_risk": 1}, "pos_state": {"a": 1}}
        with mock.patch.dict(os.environ, {"PRIVATE_STATE": "", "GITHUB_ACTIONS": "true", "HAS_PRIVATE": "false"}), mock.patch.object(P, "ROOT", self.root):
            P.save_status(sf, st); self.assertEqual(P.read(sf), st); self.assertEqual(P.positions_file("x"), "x")
            with mock.patch.dict(os.environ, {"HAS_PRIVATE": "true"}):
                self.assertEqual(P.state(), "fail", "鍵があるのに開く手順が動かなかった時")
        self.assertEqual(subprocess.run(["git", "check-ignore", "private/x"], cwd=ROOT, capture_output=True).returncode, 0)


if __name__ == "__main__":
    unittest.main()
