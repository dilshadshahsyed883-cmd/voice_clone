"""Offline browser-event regression tests for required voice and rename."""
import subprocess
import unittest
from pathlib import Path


class BrowserActionTests(unittest.TestCase):
    def test_compact_history_styles(self):
        css = (Path(__file__).resolve().parents[1] / "web" / "style.css").read_text()
        self.assertRegex(css, r"\.job\{[^}]*padding:8px 10px;margin-bottom:6px")
        self.assertRegex(css, r"\.job-info\{display:flex;align-items:center")
        self.assertRegex(css, r"\.job-title\{[^}]*text-overflow:ellipsis;white-space:nowrap")
        self.assertRegex(css, r"\.job-meta\{[^}]*min-width:0;max-width:72%")
        self.assertRegex(css, r"\.job-meta \.status\{flex:none;white-space:nowrap")

    def test_voice_gate_and_blank_rename(self):
        source = Path(__file__).resolve().parents[1] / "web" / "app.js"
        script = r"""
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const calls = [], downloads = [], elements = new Map();
let focused = "", job = {id:"job-1",title:"Original title",voice_id:"voice-1",status:"completed"};
class Node {
  constructor(id) {
    this.id=id; this.value=""; this.disabled=false; this.open=false;
    this.parentElement={scrollTop:0}; this.classes=new Set();
    this.classList={toggle:(name,on)=>on?this.classes.add(name):this.classes.delete(name)};
  }
  setAttribute(){}
  removeAttribute(){}
  addEventListener(){}
  replaceChildren(){}
  querySelector(){return null;}
  querySelectorAll(){return [];}
  focus(){focused=this.id;}
  showModal(){this.open=true;}
  close(){this.open=false;}
  pause(){}
  load(){}
  set innerHTML(value){
    this.html=value;
    if(this.id==="action-body"&&value.includes('id="new-title"')){
      assert(!value.includes('value='),"rename must not prefill a title");
      elements.set("new-title",new Node("new-title"));
    }
  }
  get innerHTML(){return this.html;}
}
function el(id){if(!elements.has(id))elements.set(id,new Node(id));return elements.get(id);}
const document={getElementById:el,querySelectorAll:()=>[],addEventListener(){},documentElement:{dataset:{}},body:{append(){}},createElement:()=>({click(){downloads.push(this.href);},remove(){}})};
const context={document,Audio:Node,Option:Node,localStorage:{getItem:()=>null},
  crypto:{randomUUID:()=>"request-1"},setTimeout:()=>0,clearTimeout(){},setInterval:()=>0,clearInterval(){},
  fetch:async(url,options={})=>{
    calls.push({url,method:options.method||"GET",body:options.body});
    let data={};
    if(url==="/api/preferences")data={voice_id:""};
    if(url==="/api/voices")data={voices:[{id:"voice-1",name:"Voice one"}]};
    if(url.startsWith("/api/jobs?"))data={items:[job],page:1,pages:1};
    if(url==="/api/jobs/job-1"&&options.method==="PATCH"){job={...job,title:JSON.parse(options.body).title};return {ok:true,status:204};}
    return {ok:true,status:200,json:async()=>data};
  }};
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const action=(id,action)=>({target:{closest:()=>({dataset:{id,action}})}});
(async()=>{
  vm.runInNewContext(fs.readFileSync(process.argv[1],"utf8"),context);
  assert.equal(el("generate").disabled,true,"loading gate");
  await tick();
  assert.equal(el("generate").disabled,false);
  assert(el("generate").classes.has("needs-voice"));
  await el("generate").onclick();
  assert(el("voice-dialog").open);
  assert.equal(el("voice-dialog-hint").textContent,"Please select a voice first.");
  assert.equal(focused,"search");
  assert(!calls.some(c=>c.url==="/api/jobs"&&c.method==="POST"));
  el("close-voices").onclick();
  el("pick-voice").onclick();
  assert.equal(el("voice-dialog-hint").textContent,"Search, filter, and choose a voice for this generation.");
  await el("voice-list").onclick(action("voice-1","choose"));
  assert.equal(el("generate").disabled,true,"empty script stays disabled");
  el("script").value="Narration";el("script").oninput();
  assert.equal(el("generate").disabled,false);
  assert(!el("generate").classes.has("needs-voice"));
  await el("generate").onclick();await tick();
  assert.equal(calls.filter(c=>c.url==="/api/jobs"&&c.method==="POST").length,1);
  const history=el("history-list").innerHTML;
  assert.match(history, /class="job-info"><div class="job-title" title="Original title">Original title<\/div><div class="job-meta"><span class="muted job-voice" title="Voice one">Voice one<\/span><span class="status completed">Completed<\/span>/);
  for(const actionName of ["play","seek","share","download","restore","rename","delete"])
    assert(history.includes('data-action="'+actionName+'"'),"Missing history action: "+actionName);
  const download=()=>el("history-list").onclick(action("job-1","download"));
  await download();
  assert.deepEqual(downloads.splice(0),["/api/jobs/job-1/download"]);
  for(const status of ["pending","running","completed","failed","disabled"]){
    job={...job,transcription_status:status};
    el("history-tab").onclick();await tick();
    const markup=el("history-list").innerHTML;
    assert.equal((markup.match(/data-action="download"/g)||[]).length,1);
    assert(!markup.includes('data-action="transcript"'));
    if(["pending","running"].includes(status)){
      assert(markup.includes('aria-busy="true"'));
      assert(markup.includes('class="download-spinner"'));
      await download();assert.deepEqual(downloads.splice(0),[]);
    }else{
      assert(!markup.includes('class="download-spinner"'));
      assert(markup.includes(status==="completed"?">↓ Downloads</button>":">↓ Download</button>"));
      await download();
      assert.deepEqual(downloads.splice(0),status==="completed"?["/api/jobs/job-1/download","/api/jobs/job-1/transcript"]:["/api/jobs/job-1/download"]);
    }
  }
  const rename=()=>el("history-list").onclick(action("job-1","rename"));
  await rename();
  assert.equal(el("new-title").value,"");assert.equal(focused,"new-title");
  assert(el("action-confirm").disabled);
  el("new-title").value="   ";el("new-title").oninput();
  assert(el("action-confirm").disabled);
  await el("action-form").onsubmit({preventDefault(){}});
  el("action-cancel").onclick();
  assert.equal(job.title,"Original title");
  assert(!calls.some(c=>c.method==="PATCH"));
  await rename();el("new-title").value="  New title  ";el("new-title").oninput();
  assert.equal(el("action-confirm").disabled,false);
  await el("action-form").onsubmit({preventDefault(){}});
  assert.equal(job.title,"New title");
  assert.equal(el("action-dialog").open,false);
  assert.equal(calls.filter(c=>c.method==="PATCH").length,1);
})().catch(err=>{console.error(err);process.exitCode=1;});
"""
        subprocess.run(["node", "-e", script, str(source)], check=True)
