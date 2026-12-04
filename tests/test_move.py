"""引き継ぎコード（carry-move.js）: 往復・別アプリのキーを運ばない・壊れたコードを拒否。node が無ければスキップ。"""
import json, os, shutil, subprocess, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JS = r"""
global.btoa=s=>Buffer.from(s,'binary').toString('base64');global.atob=s=>Buffer.from(s,'base64').toString('binary');
function mk(init){const m=new Map(Object.entries(init||{}));return{get length(){return m.size},key:i=>[...m.keys()][i]??null,
 getItem:k=>m.has(k)?m.get(k):null,setItem:(k,v)=>m.set(k,String(v)),dump:()=>Object.fromEntries(m)}}
require(process.argv[1]);
const o=mk({carry_gh:'github_pat_TEST',carry_cfg:'{"eq":300000}',carry_positions:'[{"sym":"MXN_JPY","note":"日本語🎉"}]',fxnavi_gh:'OTHER'});
const n=mk({});
const A=createMove({codePrefix:'CARRYNAVI-MOVE1:',keyPrefixes:['carry_'],storage:o});
const B=createMove({codePrefix:'CARRYNAVI-MOVE1:',keyPrefixes:['carry_'],storage:n});
const moved=B.apply('ゴミ '+A.code()+' \n');
console.log(JSON.stringify({moved,store:n.dump(),bad:B.apply('CARRYNAVI-MOVE1:@@@'),other:B.apply('FXNAVI-MOVE1:'+A.code().split(':')[1])}));
"""

@unittest.skipUnless(shutil.which("node"), "node が無い")
class MoveCode(unittest.TestCase):
    def setUp(self):
        out = subprocess.run(["node", "-e", JS, os.path.join(ROOT, "carry-move.js")],
                             capture_output=True, text=True, check=True).stdout
        self.r = json.loads(out)

    def test_roundtrip(self):
        self.assertEqual(self.r["moved"], 3)
        self.assertEqual(self.r["store"]["carry_gh"], "github_pat_TEST")
        self.assertIn("日本語🎉", self.r["store"]["carry_positions"])

    def test_other_app_keys_not_moved(self):
        self.assertNotIn("fxnavi_gh", self.r["store"])

    def test_broken_or_foreign_code_rejected(self):
        self.assertEqual(self.r["bad"], 0)
        self.assertEqual(self.r["other"], 0)

if __name__ == "__main__":
    unittest.main()
