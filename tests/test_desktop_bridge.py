"""Exercise the main-frame product bridge through a real, hidden Electron window."""
import json
from pathlib import Path
import shutil
import subprocess
import os
import tempfile
import unittest


class ProductBridgeTest(unittest.TestCase):
    def test_installed_index_privilege_on_real_electron(self):
        supplied = os.environ.get("XT_ELECTRON")
        electron = Path(supplied) if supplied else None
        if not electron or not electron.exists():
            self.skipTest("Electron runtime unavailable")
        source = Path(__file__).resolve().parents[1] / "desktop"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "dist").mkdir()
            for name in ("cloud-entry.mjs", "cloud-bootstrap.mjs", "cloud-build.mjs"):
                shutil.copyfile(source / name, root / name)
            (root / "package.json").write_text(json.dumps({"name":"product-bridge-test","version":"1.0.0","main":"cloud-entry.mjs"}))
            (root / "dist/index.html").write_text("<!doctype html><title>test</title>")
            (root / "dist/preload.cjs").write_text("""
const {contextBridge,ipcRenderer} = require('electron');
contextBridge.exposeInMainWorld('testRequest',(url, options)=>ipcRenderer.invoke('pa-cloud:request',url,options));
""")
            (root / "dist/electron-main.mjs").write_text("""
import {app, BrowserWindow,protocol} from 'electron'
import {cloudTransport,setCloudPrimary} from '../cloud-bootstrap.mjs'
import {fileURLToPath} from 'node:url'
import {writeFileSync} from 'node:fs'
protocol.registerSchemesAsPrivileged([{scheme:'pa-cloud',privileges:{standard:true,secure:true,supportFetchAPI:true}}])
const result = new URL('../result.json',import.meta.url)
app.whenReady().then(async () => {
  const options = {show:false, webPreferences:{preload:fileURLToPath(new URL('./preload.cjs',import.meta.url))}}
  const primary = new BrowserWindow(options), other = new BrowserWindow(options)
  setCloudPrimary(primary.webContents)
  cloudTransport.product = async (url,method,body)=>({status:200,body:{url,method,body:body ? JSON.parse(body) : null}})
  try {
    const url = new URL('./index.html',import.meta.url).href
    await primary.loadURL(url + '#/inbox')
    await other.loadURL(url)
    const call = "window.testRequest('pa-cloud://api/v1/workspace/open',{method:'POST',body:{ok:true}})"
    const allowed = await primary.webContents.executeJavaScript(call)
    const refused = await other.webContents.executeJavaScript(call)
    const patch = await primary.webContents.executeJavaScript("window.testRequest('pa-cloud://api/v1/conversations/archived',{method:'PATCH',body:{archived:false,expected_version:2}})")
    writeFileSync(result,JSON.stringify({allowed,refused,patch}))
  } catch (error) {writeFileSync(result,JSON.stringify({error:String(error)}))}
  finally {app.quit()}
})
""", encoding="utf8")
            run = subprocess.run([str(electron), str(root), "--user-data-dir="+str(root/"profile"), "--disable-gpu"],
                                 capture_output=True, timeout=40, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.assertEqual(run.returncode, 0)
            result = json.loads((root / "result.json").read_text())
            self.assertNotIn("error",result)
            self.assertEqual(result["patch"],{"status":200,"body":{"url":"pa-cloud://api/v1/conversations/archived",
                "method":"PATCH","body":{"archived":False,"expected_version":2}}})
            self.assertEqual(result["allowed"], {"status":200,"body":{
                "url":"pa-cloud://api/v1/workspace/open","method":"POST","body":{"ok":True}}})
            self.assertEqual(result["refused"]["status"], 403)


if __name__ == "__main__":
    unittest.main()
