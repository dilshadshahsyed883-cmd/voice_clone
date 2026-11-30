"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const state = {voices: [], catalogReady: false, voice: "", controls:{rate:0,pitch:0,volume:0}, favorites: new Set(), filters: {gender:"",language:"",country:""}, onlyFavorites:false, jobs:[], selected:new Set(), page:1, pages:1, tab:"settings", submitting:false, historyBusy:false, historySeq:0, prefsReady:false};
  const PAGE_SIZE = 20;
  const enc = encodeURIComponent;
  const audio = new Audio(), sample = new Audio();
  audio.preload = "none"; sample.preload = "none";
  let playing = "", previewing = "", toastTimer, pollTimer, saveTimer, saveChain = Promise.resolve(), historySignature = "", actionHandler = null, pendingSubmission = null;
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  function toast(message){$("toast").textContent=String(message);$("toast").hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(()=>$("toast").hidden=true,4200);}
  function connection(message){$("connection").textContent=message;}
  function errorMessage(e){return e instanceof Error?e.message:String(e);}
  async function api(path, options={}){
    const response=await fetch("/api"+path,{...options,headers:{Accept:"application/json",...(options.body?{"Content-Type":"application/json"}:{}),...options.headers},cache:"no-store"});
    if(!response.ok){let message="Request failed ("+response.status+")";try{const data=await response.json();if(typeof data.detail==="string")message=data.detail;}catch(_){}throw new Error(message);}
    if(response.status===204)return null;
    return response.json();
  }
  const json = (method, body) => ({method,body:JSON.stringify(body)});
  let groqBusy=false;
  function groqConfigured(configured){
    $("groq-open").textContent=configured?"Groq API key ✓":"Add Groq API key";
    $("groq-remove").hidden=!configured;
  }
  function groqWorking(busy){
    groqBusy=busy;
    for(const id of ["groq-save","groq-remove","groq-close","groq-key"])$(id).disabled=busy;
  }
  $("groq-open").onclick=async()=>{
    $("groq-key").value="";$("groq-message").textContent="";$("groq-dialog").showModal();groqWorking(true);
    try{const d=await api("/groq");groqConfigured(d.configured);$("groq-message").textContent=d.configured?"Key saved. New narrations include JSON.":"";}
    catch(e){$("groq-message").textContent=errorMessage(e);}finally{groqWorking(false);}
  };
  $("groq-close").onclick=()=>$("groq-dialog").close();
  $("groq-dialog").addEventListener("cancel",e=>{if(groqBusy)e.preventDefault();});
  $("groq-dialog").addEventListener("close",()=>{$("groq-key").value="";});
  $("groq-form").onsubmit=async e=>{
    e.preventDefault();if(groqBusy)return;const key=$("groq-key").value.trim();if(!key)return;
    groqWorking(true);$("groq-message").textContent="Verifying…";
    try{await api("/groq",json("PUT",{key}));groqConfigured(true);$("groq-key").value="";$("groq-message").textContent="Verified and saved.";}
    catch(e){$("groq-message").textContent=errorMessage(e);}finally{groqWorking(false);}
  };
  $("groq-remove").onclick=async()=>{
    if(groqBusy)return;groqWorking(true);
    try{await api("/groq",{method:"DELETE"});groqConfigured(false);$("groq-key").value="";$("groq-message").textContent="Key removed.";}
    catch(e){$("groq-message").textContent=errorMessage(e);}finally{groqWorking(false);}
  };
  function empty(text,retry){return '<div class="empty">'+esc(text)+(retry?'<br><button data-action="'+retry+'">Retry</button>':"")+"</div>";}
  function voiceById(id){return state.voices.find(v=>v.id===id);}
  function updateEditor(){
    const count=Array.from($("script").value).length;
    $("count").textContent=count.toLocaleString()+" / 20,000";
    const needsVoice=state.catalogReady&&state.prefsReady&&!voiceById(state.voice)&&!state.submitting;
    $("generate").disabled=state.submitting||!state.catalogReady||!state.prefsReady||(!needsVoice&&(!$("script").value.trim()||count>20000));
    $("generate").classList.toggle("needs-voice",needsVoice);
    $("generate").setAttribute("aria-label",needsVoice?"Generate — select a voice first":"Generate");
    $("generate").textContent=state.submitting?"Submitting…":"✧ Generate";
  }
  function showVoice(){
    const v=voiceById(state.voice);
    $("voice-name").textContent=v?v.name:"Select voice";
    $("voice-info").textContent=v?[v.language,v.country,v.gender].filter(Boolean).join(" · "):"Choose from all available voices";
    updateEditor();
  }
  function setControls(source){
    for(const key of ["rate","pitch","volume"]){
      const n=source?.[key], limit=key==="pitch"?100:50;
      state.controls[key]=Number.isInteger(n)&&Math.abs(n)<=limit?n:0;
      $(key).value=String(state.controls[key]);
    }
    showControls();
  }
  function showControls(){
    const {rate,pitch,volume}=state.controls;
    $("rate-value").textContent=(1+rate/100).toFixed(2)+"x";
    $("pitch-value").textContent=(pitch>0?"+":"")+pitch+" Hz";
    $("volume-value").textContent=(100+volume)+"%";
    for(const key of ["rate","pitch","volume"])$(key).disabled=!state.prefsReady;
    $("reset-controls").disabled=!state.prefsReady;
  }
  for(const key of ["rate","pitch","volume"]){
    $(key).oninput=()=>{state.controls[key]=Number($(key).value);showControls();};
    $(key).onchange=()=>persistPrefs();
  }
  $("reset-controls").onclick=()=>{setControls({});persistPrefs();};
  function prefSnapshot(){return {...state.controls,voice_id:state.voice,favorites:[...state.favorites],filters:{...state.filters},only_favorites:state.onlyFavorites};}
  function persistPrefs(){
    if(!state.prefsReady)return;
    clearTimeout(saveTimer);
    saveTimer=setTimeout(()=>{const body=prefSnapshot();saveChain=saveChain.catch(()=>{}).then(()=>api("/preferences",json("PUT",body))).then(()=>{$("settings-error").hidden=true;}).catch(e=>{$("settings-error").textContent="Settings could not be saved: "+errorMessage(e);$("settings-error").hidden=false;toast("Settings not saved.");});},250);
  }
  async function loadPrefs(){
    try{
      const p=await api("/preferences");
      state.voice=typeof p.voice_id==="string"?p.voice_id:"";
      state.favorites=new Set(Array.isArray(p.favorites)?p.favorites:[]);
      for(const key of Object.keys(state.filters))state.filters[key]=typeof p.filters?.[key]==="string"?p.filters[key]:"";
      state.onlyFavorites=Boolean(p.only_favorites);state.prefsReady=true;setControls(p);
      $("settings-error").hidden=true;connection("Connected");showVoice();renderFilterOptions();renderVoices();
    }catch(e){state.prefsReady=false;showControls();connection("Backend unavailable");$("settings-error").textContent="Backend unavailable. Reload the page to retry: "+errorMessage(e);$("settings-error").hidden=false;updateEditor();}
  }
  async function loadCatalog(){
    $("voice-count").textContent="Loading voices…";
    $("voice-list").innerHTML=empty("Fetching the Edge TTS voice catalog…");
    try{
      const result=await api("/voices");
      if(!Array.isArray(result.voices))throw new Error("Invalid voice catalog");
      state.voices=result.voices.filter(v=>typeof v.id==="string"&&typeof v.name==="string").sort((a,b)=>a.name.localeCompare(b.name)||String(a.locale).localeCompare(String(b.locale)));
      state.catalogReady=state.voices.length>0;
      if(!state.catalogReady)throw new Error("No voices returned");
      if(state.voice&&!voiceById(state.voice))state.voice="";
      renderFilterOptions();showVoice();renderVoices();
      if(state.prefsReady)connection("Connected");
    }catch(e){state.catalogReady=false;showVoice();$("voice-count").textContent="Voice catalog unavailable";$("voice-list").innerHTML=empty(errorMessage(e),"reload-voices");}
  }
  function renderFilterOptions(){
    for(const key of Object.keys(state.filters)){
      const values=[...new Set(state.voices.map(v=>v[key]).filter(v=>typeof v==="string"&&v))].sort((a,b)=>a.localeCompare(b));
      const select=$(key);select.replaceChildren(new Option("All",""),...values.map(x=>new Option(x,x)));
      if(values.includes(state.filters[key]))select.value=state.filters[key];
      else if(state.catalogReady)state.filters[key]="";
    }
  }
  function renderVoices(){
    if(!state.catalogReady)return;
    const query=$("search").value.trim().toLowerCase();
    const list=state.voices.filter(v=>(!query||[v.name,v.id,v.language,v.country,v.gender,v.locale].join(" ").toLowerCase().includes(query))&&Object.entries(state.filters).every(([k,val])=>!val||v[k]===val)&&(!state.onlyFavorites||state.favorites.has(v.id)));
    $("only-favorites").textContent=state.onlyFavorites?"★":"☆";$("only-favorites").setAttribute("aria-pressed",String(state.onlyFavorites));
    $("voice-count").textContent="Showing "+list.length+" of "+state.voices.length+" available voices";
    $("voice-list").innerHTML=list.map(v=>'<div class="voice-row '+(state.voice===v.id?"selected":"")+'"><button class="voice-choice" data-action="choose" data-id="'+esc(v.id)+'"><strong>'+esc(v.name)+(state.voice===v.id?" ✓":"")+'</strong><small>'+esc([v.language,v.country,v.gender].filter(Boolean).join(" - "))+'</small><code>'+esc(v.id)+'</code></button><button class="icon-btn" data-action="sample" data-id="'+esc(v.id)+'" title="Play sample" aria-label="Play sample for '+esc(v.name)+'">'+(previewing===v.id?"■":"▷")+'</button><button class="icon-btn" data-action="copy" data-id="'+esc(v.id)+'" title="Copy voice ID" aria-label="Copy voice ID">▢</button><button class="icon-btn '+(state.favorites.has(v.id)?"favorite":"")+'" data-action="favorite" data-id="'+esc(v.id)+'" aria-pressed="'+state.favorites.has(v.id)+'" title="Favorite" aria-label="Favorite '+esc(v.name)+'">'+(state.favorites.has(v.id)?"★":"☆")+'</button></div>').join("")||empty("No matching voices. Try resetting the filters.");
  }
  function stopSample(){sample.pause();sample.removeAttribute("src");sample.load();previewing="";renderVoices();}
  async function copy(text){try{await navigator.clipboard.writeText(text);toast("Copied.");}catch(_){openAction("Copy",'<input id="copy-value" readonly value="'+esc(text)+'">',"Close",async()=>{});$("copy-value").select();}}
  function openVoicePicker(required=false){
    $("voice-dialog-hint").textContent=required?"Please select a voice first.":"Search, filter, and choose a voice for this generation.";
    if(!$("voice-dialog").open)$("voice-dialog").showModal();
    if(!state.catalogReady)loadCatalog();else renderVoices();
    $("search").focus();
  }
  $("pick-voice").onclick=()=>openVoicePicker();
  $("close-voices").onclick=()=>$("voice-dialog").close();
  $("voice-dialog").addEventListener("close",stopSample);
  $("search").oninput=renderVoices;
  $("toggle-filters").onclick=()=>{const hidden=$("filters").hidden;$("filters").hidden=!hidden;$("toggle-filters").setAttribute("aria-expanded",String(hidden));};
  for(const key of Object.keys(state.filters))$(key).onchange=()=>{state.filters[key]=$(key).value;renderVoices();persistPrefs();};
  $("only-favorites").onclick=()=>{state.onlyFavorites=!state.onlyFavorites;renderVoices();persistPrefs();};
  $("reset-filters").onclick=()=>{$("search").value="";for(const key of Object.keys(state.filters)){$(key).value="";state.filters[key]="";}state.onlyFavorites=false;renderVoices();persistPrefs();};
  $("voice-list").onclick=async e=>{
    const b=e.target.closest("[data-action]");if(!b)return;
    if(b.dataset.action==="reload-voices"){await loadCatalog();return;}
    const v=voiceById(b.dataset.id);if(!v)return;
    switch(b.dataset.action){
      case "choose":state.voice=v.id;showVoice();persistPrefs();$("voice-dialog").close();break;
      case "favorite":if(state.favorites.has(v.id))state.favorites.delete(v.id);else state.favorites.add(v.id);renderVoices();persistPrefs();break;
      case "copy":await copy(v.id);break;
      case "sample":
        if(previewing===v.id){stopSample();break;}
        audio.pause();stopSample();previewing=v.id;renderVoices();
        sample.src="/api/voices/"+enc(v.id)+"/preview?"+new URLSearchParams(state.controls);
        try{await sample.play();}catch(e){if(previewing===v.id){stopSample();toast("Voice sample unavailable: "+errorMessage(e));}}
        break;
    }
  };
  sample.addEventListener("ended",stopSample);
  function fmt(seconds){const n=Math.max(0,Math.floor(Number(seconds)||0));return Math.floor(n/60)+":"+String(n%60).padStart(2,"0");}
  function jobDate(value){const date=new Date(value);return Number.isNaN(date.getTime())?"":date.toLocaleString();}
  const completed = j => j.status==="completed";
  const transcribing = j => ["pending","running"].includes(j.transcription_status);
  function downloadButton(j,id){
    const waiting=transcribing(j), paired=j.transcription_status==="completed";
    const title=waiting?"Generating JSON":paired?"Download MP3 and JSON":j.transcription_status==="failed"?"JSON unavailable; download MP3":"Download MP3";
    return '<button data-action="download" data-id="'+id+'" title="'+title+'" aria-label="'+title+'"'+(waiting?' disabled aria-busy="true"':"")+">'+(waiting?'<span class="download-spinner" aria-hidden="true"></span> ':"↓ ")+(paired||waiting?"Downloads":"Download")+"</button>";
  }
  const active = j => ["queued","processing","generating"].includes(j.status);
  function statusLabel(status){return ({queued:"Queued",processing:"Generating",generating:"Generating",completed:"Completed",failed:"Failed",cancelled:"Cancelled",paused:"Paused"})[status]||"Unknown";}
  function updateSelection(){
    const ids=state.jobs.map(j=>j.id);
    $("select-page").checked=ids.length>0&&ids.every(id=>state.selected.has(id));
    $("select-page").indeterminate=ids.some(id=>state.selected.has(id))&&!$("select-page").checked;
    $("select-page").disabled=ids.length===0;
    $("selection-label").textContent=state.selected.size?state.selected.size+" selected":"Select";
    $("bulk-delete").hidden=!state.selected.size;
    $("bulk-download").hidden=!state.selected.size||![...state.selected].every(id=>state.jobs.some(j=>j.id===id&&completed(j)));
  }
  function renderHistory(force=false){
    // Chunk counters are internal; do not rebuild the animated bar on each chunk update.
    const signature=JSON.stringify(state.jobs.map(({completed_chunks,total_chunks,...visible})=>visible));
    if(!force&&signature===historySignature)return;
    historySignature=signature;
    const openMenu=$("history-list").querySelector("details[open]")?.dataset.id;
    const scroll=$("history-list").parentElement.scrollTop;
    $("history-list").innerHTML=state.jobs.map(j=>{
      const id=esc(j.id), done=completed(j), isActive=active(j), voice=voiceById(j.voice_id);
      const duration=Math.max(0,Number(j.duration_seconds)||0), voiceName=esc(j.voice_name||voice?.name||j.voice_id);
      return '<article class="job" data-job="'+id+'"><div class="job-head"><input type="checkbox" data-action="select" data-id="'+id+'" aria-label="Select narration" '+(state.selected.has(j.id)?"checked ":"")+""+'><div class="job-info"><div class="job-title" title="'+esc(j.title)+'">'+esc(j.title||"Narration")+'</div><div class="job-meta"><span class="muted job-voice" title="'+voiceName+'">'+voiceName+'</span><span class="status '+(done?"completed":j.status==="failed"?"failed":"")+'">'+statusLabel(j.status)+'</span></div></div>'+'<details class="job-menu" data-id="'+id+'" '+(openMenu===j.id?"open":"")+'><summary aria-label="Narration actions">⋮</summary><div class="menu-items">'+'<button data-action="rename" data-id="'+id+'">✎ Rename</button>'+'<button class="danger" data-action="delete" data-id="'+id+'">Delete</button></div></details>'+'</div>'+
      (done?'<div class="audio-row"><button data-action="play" data-id="'+id+'" aria-label="Play or pause">'+(playing===j.id&&!audio.paused?"Ⅱ":"▷")+'</button><input type="range" class="seek" data-action="seek" data-id="'+id+'" min="0" max="'+duration+'" step="0.1" value="'+(playing===j.id?audio.currentTime:0)+'" aria-label="Audio position"><span class="time">'+fmt(playing===j.id?audio.currentTime:0)+' / '+fmt(duration)+'</span></div>':isActive?'<div class="job-progress'+(j.status==="queued"?" queued":"")+'" role="progressbar" aria-label="'+(j.status==="queued"?"Narration queued":"Generating narration")+'"><span aria-hidden="true"></span></div>':j.status==="failed"?'<p class="inline-error">'+esc(j.error||"Generation failed.")+'</p><button data-action="retry" data-id="'+id+'">Retry</button>':"")+
      '<div class="job-bottom"><time>'+esc(jobDate(j.created_at))+'</time>'+(done?'<button data-action="share" data-id="'+id+'">Share</button>'+downloadButton(j,id):"")+'<button data-action="restore" data-id="'+id+'" title="Restore script and voice" aria-label="Restore script and voice">↶</button></div></article>';
    }).join("")||empty("No narration history yet. Generate your first script.");
    $("history-list").parentElement.scrollTop=scroll;
    $("page-label").textContent="Page "+state.page+" of "+state.pages;
    document.querySelectorAll("[data-page]").forEach(b=>b.disabled=["first","prev"].includes(b.dataset.page)?state.page<=1:state.page>=state.pages);
    updateSelection();syncAudio();
  }
  async function loadHistory(page=state.page,{force=false}={}){
    if(state.historyBusy&&!force)return;
    const seq=++state.historySeq;state.historyBusy=true;
    try{
      const result=await api("/jobs?page="+page+"&page_size="+PAGE_SIZE);
      if(seq!==state.historySeq)return;
      if(!Array.isArray(result.items))throw new Error("Invalid history response");
      state.jobs=result.items;state.page=Math.max(1,Number(result.page)||1);state.pages=Math.max(1,Number(result.pages)||1);
      const eligible=new Set(state.jobs.map(j=>j.id));state.selected=new Set([...state.selected].filter(id=>eligible.has(id)));
      renderHistory(force);
    }catch(e){if(seq!==state.historySeq)return;if(!state.jobs.length){$("history-list").innerHTML=empty("History unavailable: "+errorMessage(e),"reload-history");}else if(force)toast(errorMessage(e));}
    finally{if(seq===state.historySeq)state.historyBusy=false;}
  }
  function switchTab(tab){
    state.tab=tab;
    for(const key of ["settings","history"]){$(key+"-tab").setAttribute("aria-selected",String(tab===key));$(key+"-panel").hidden=tab!==key;}
    clearInterval(pollTimer);
    if(tab==="history"){loadHistory(state.page,{force:true});pollTimer=setInterval(()=>{if(!document.hidden&&state.tab==="history"&&!$("action-dialog").open&&!$("history-list").querySelector("details[open]"))loadHistory();},2500);}
  }
  $("settings-tab").onclick=()=>switchTab("settings");$("history-tab").onclick=()=>switchTab("history");$("edge-nav").onclick=()=>switchTab("settings");
  function syncAudio(){
    for(const row of $("history-list").querySelectorAll("[data-job]")){
      const job=state.jobs.find(j=>j.id===row.dataset.job);if(!job||!completed(job))continue;
      const current=playing===job.id?audio.currentTime:0, duration=playing===job.id&&Number.isFinite(audio.duration)?audio.duration:Number(job.duration_seconds)||0;
      const seek=row.querySelector(".seek");if(seek&&document.activeElement!==seek){seek.max=duration;seek.value=current;}
      row.querySelector(".time").textContent=fmt(current)+" / "+fmt(duration);
      row.querySelector('[data-action="play"]').textContent=playing===job.id&&!audio.paused?"Ⅱ":"▷";
    }
  }
  ["timeupdate","play","pause","loadedmetadata","ended"].forEach(event=>audio.addEventListener(event,syncAudio));
  audio.addEventListener("error",()=>{if(playing)toast("Audio could not be loaded.");});
  async function playJob(j){stopSample();if(playing===j.id&&!audio.paused){audio.pause();return;}if(playing!==j.id){audio.pause();playing=j.id;audio.src="/api/jobs/"+enc(j.id)+"/audio";}try{await audio.play();}catch(e){toast("Playback unavailable: "+errorMessage(e));}syncAudio();}
  function openAction(title,body,label,handler){
    $("action-title").textContent=title;$("action-body").innerHTML=body;$("action-confirm").textContent=label;$("action-confirm").disabled=false;actionHandler=handler;$("action-dialog").showModal();
  }
  $("action-cancel").onclick=()=>$("action-dialog").close();
  $("action-form").onsubmit=async e=>{e.preventDefault();if(!actionHandler||$("action-confirm").disabled)return;$("action-confirm").disabled=true;try{await actionHandler();$("action-dialog").close();}catch(err){$("action-confirm").disabled=false;toast(errorMessage(err));}};
  function closeMenus(except=null){document.querySelectorAll(".job-menu[open]").forEach(x=>{if(x!==except)x.open=false;});}
  // Native details elements stay open on outside clicks unless explicitly closed.
  // Capture before delegated controls can rebuild the history list.
  document.addEventListener("click",e=>{
    const menu=e.target instanceof Element?e.target.closest(".job-menu"):null;
    closeMenus(menu);
  },true);
  document.addEventListener("keydown",e=>{
    if(e.key!=="Escape"||$("action-dialog").open)return;
    const menu=document.querySelector(".job-menu[open]");
    if(!menu)return;
    closeMenus();
    menu.querySelector("summary")?.focus();
    e.preventDefault();
  });
  function downloadFile(id,kind){const a=document.createElement("a");a.href="/api/jobs/"+enc(id)+"/"+kind;a.download="";document.body.append(a);a.click();a.remove();}
  function downloadJob(job){
    if(transcribing(job))return;
    downloadFile(job.id,"download");
    if(job.transcription_status==="completed")downloadFile(job.id,"transcript");
  }
  async function removeJobs(ids){
    if(ids.length===1)await api("/jobs/"+enc(ids[0]),{method:"DELETE"});else await api("/jobs/bulk-delete",json("POST",{ids}));
    if(ids.includes(playing)){audio.pause();audio.removeAttribute("src");audio.load();playing="";}
    ids.forEach(id=>state.selected.delete(id));await loadHistory(1,{force:true});toast("Narration deleted.");
  }
  function confirmDelete(ids){const hasActive=state.jobs.some(j=>ids.includes(j.id)&&active(j));openAction("Delete narration"+(ids.length>1?"s":"")+"?",'<p>Delete '+ids.length+' selected narration'+(ids.length>1?"s":"")+' and associated audio files?'+(hasActive?' Queued jobs will be removed and any active generation cancelled.':'')+'</p>',"Delete",()=>removeJobs(ids));}
  $("history-list").onclick=async e=>{
    const b=e.target.closest("[data-action]");if(!b)return;
    const action=b.dataset.action;
    if(action==="reload-history"){await loadHistory(state.page,{force:true});return;}
    const j=state.jobs.find(x=>x.id===b.dataset.id);if(!j)return;
    if(action==="select"){b.checked?state.selected.add(j.id):state.selected.delete(j.id);updateSelection();return;}
    if(action==="seek")return;
    closeMenus();
    try{
      switch(action){
        case "play":await playJob(j);break;
        case "download":downloadJob(j);break;
        case "restore":{
          const restore=async()=>{const full=await api("/jobs/"+enc(j.id));if(typeof full.script!=="string")throw new Error("Original script unavailable");$("script").value=full.script;state.voice=full.voice_id||"";setControls(full);showVoice();persistPrefs();switchTab("settings");toast("Script, voice and controls restored.");};
          if($("script").value.trim())openAction("Restore narration?",'<p>This replaces the current editor text. It does not generate audio.</p>',"Restore",restore);else await restore();break;
        }
        case "rename":{
          openAction("Rename narration",'<input id="new-title" aria-label="Narration name" maxlength="75" required placeholder="Enter a new name">',"Save",async()=>{
            const input=$("new-title"),title=input.value.trim();
            if(!title)throw new Error("Enter a name");
            input.disabled=true;
            try{await api("/jobs/"+enc(j.id),json("PATCH",{title}));await loadHistory(state.page,{force:true});}
            finally{input.disabled=false;}
          });
          const input=$("new-title");
          $("action-confirm").disabled=true;
          input.oninput=()=>{$("action-confirm").disabled=input.disabled||!input.value.trim();};
          input.focus();
          break;
        }
        case "delete":confirmDelete([j.id]);break;
        case "retry":await api("/jobs/"+enc(j.id)+"/retry",{method:"POST"});await loadHistory(state.page,{force:true});break;
        case "share":{
          const shared=await api("/jobs/"+enc(j.id)+"/share",{method:"POST"});
          if(typeof shared.url!=="string")throw new Error("Share URL unavailable");
          openAction("Share narration",'<p>Anyone with this link may listen.</p><input id="share-url" readonly aria-label="Share link" value="'+esc(shared.url)+'"><p><button type="button" id="revoke-share">Revoke link</button></p>',"Copy link",async()=>{await navigator.clipboard.writeText(shared.url);toast("Link copied.");});
          $("revoke-share").onclick=async()=>{try{await api("/jobs/"+enc(j.id)+"/share",{method:"DELETE"});$("action-dialog").close();toast("Share link revoked.");}catch(err){toast(errorMessage(err));}};break;
        }
      }
    }catch(err){toast(errorMessage(err));}
  };
  $("history-list").oninput=e=>{if(e.target.dataset.action!=="seek")return;const j=state.jobs.find(x=>x.id===e.target.dataset.id);if(!j)return;const row=e.target.closest("[data-job]");row.querySelector(".time").textContent=fmt(e.target.value)+" / "+fmt(e.target.max);};
  $("history-list").onchange=async e=>{if(e.target.dataset.action!=="seek")return;const j=state.jobs.find(x=>x.id===e.target.dataset.id);if(!j)return;const target=Number(e.target.value);if(playing!==j.id){audio.pause();playing=j.id;audio.src="/api/jobs/"+enc(j.id)+"/audio";}try{audio.currentTime=target;}catch(err){toast("Seek unavailable.");}syncAudio();};
  $("select-page").onchange=()=>{for(const j of state.jobs){if($("select-page").checked)state.selected.add(j.id);else state.selected.delete(j.id);}renderHistory(true);};
  $("bulk-delete").onclick=()=>confirmDelete([...state.selected]);
  $("bulk-download").onclick=async()=>{
    try{const r=await fetch("/api/jobs/bulk-download",json("POST",{ids:[...state.selected]}));if(!r.ok)throw new Error("ZIP download failed ("+r.status+")");const blob=await r.blob();const url=URL.createObjectURL(blob);const a=document.createElement("a");a.href=url;a.download="narrations.zip";document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);}catch(e){toast(errorMessage(e));}
  };
  document.querySelectorAll("[data-page]").forEach(b=>b.onclick=()=>{const target=({first:1,prev:state.page-1,next:state.page+1,last:state.pages})[b.dataset.page];if(target<1||target>state.pages)return;state.selected.clear();loadHistory(target,{force:true});});
  $("script").oninput=updateEditor;
  $("clear").onclick=()=>{$("script").value="";updateEditor();$("script").focus();};
  $("generate").onclick=async()=>{
    if(state.submitting||!state.catalogReady||!state.prefsReady||$("generate").disabled)return;
    if(!voiceById(state.voice)){switchTab("settings");openVoicePicker(true);return;}
    const script=$("script").value, voice_id=state.voice;
    if(!script.trim()||Array.from(script).length>20000)return;
    const controls={...state.controls};
    if(!pendingSubmission||pendingSubmission.script!==script||pendingSubmission.voice_id!==voice_id||Object.keys(controls).some(k=>pendingSubmission[k]!==controls[k]))pendingSubmission={script,voice_id,...controls,request_id:crypto.randomUUID()};
    state.submitting=true;updateEditor();
    try{await api("/jobs",json("POST",pendingSubmission));pendingSubmission=null;if($("script").value===script)$("script").value="";state.page=1;state.selected.clear();switchTab("history");toast("Narration queued.");if(registered)refreshEntitlement();}catch(e){toast("Submission not confirmed: "+errorMessage(e));}finally{state.submitting=false;updateEditor();}
  };
  function applyTheme(theme){document.documentElement.dataset.theme=theme;$("theme").textContent=theme==="dark"?"☀":"☾";}
  try{applyTheme(localStorage.getItem("edge-theme")||"light");}catch(_){applyTheme("light");}
  $("theme").onclick=()=>{const next=document.documentElement.dataset.theme==="dark"?"light":"dark";applyTheme(next);try{localStorage.setItem("edge-theme",next);}catch(_){}};
  showControls();updateEditor();
  let registered=false, entitlement=null, entitlementBusy=false, archivePage=1, batchPending=null, batchBusy=false;
  const formatChars=n=>Number(n).toLocaleString();
  async function refreshEntitlement(){
    if(!registered||entitlementBusy)return;
    entitlementBusy=true;
    try{
      const next=await api("/subscription");
      const previous=entitlement?.plan;
      entitlement=next;
      $("account-link").textContent=next.plan+" · My account";
      $("generator-quota").textContent=next.characters_remaining===null?"Unlimited · fair use":formatChars(next.characters_remaining)+" characters remaining";
      $("generator-quota").hidden=false;
      $("batch-open").hidden=!next.batch_generation;
      $("extended-history").hidden=!next.history_days;
      $("retention-notice").textContent="Generated audio is automatically deleted after "+next.audio_retention_hours+" hours. Please download and save your files.";
      if(previous&&previous!==next.plan){await loadCatalog();if(state.voice&&!voiceById(state.voice)){state.voice="";showVoice();}}
    }catch(e){$("generator-quota").textContent="Usage unavailable";}finally{entitlementBusy=false}
  }
  async function loadArchive(page=archivePage){
    if(!registered||!entitlement?.history_days)return;
    try{
      const result=await api("/subscription/history?page="+page);
      archivePage=result.page;
      const list=$("archive-list");list.replaceChildren();
      for(const item of result.items){
        const row=document.createElement("div");row.className="archive-record";
        const name=document.createElement("strong");name.textContent=item.title;
        const meta=document.createElement("p");meta.className="muted";meta.textContent=formatChars(item.characters)+" characters · "+new Date(item.completed_at*1000).toLocaleString();
        row.append(name,meta);
        if(item.audio_available){const link=document.createElement("a");link.href="/api/jobs/"+enc(item.job_id)+"/download";link.textContent="Download MP3";row.append(link);}
        else{
          const note=document.createElement("span");note.className="muted";note.textContent="Audio expired";row.append(note);
          const remove=document.createElement("button");remove.type="button";remove.textContent="Delete record";remove.onclick=async()=>{if(!window.confirm("Delete this history record? Character usage will not change."))return;try{await api("/subscription/history/"+enc(item.job_id),{method:"DELETE"});await loadArchive(archivePage);}catch(e){toast(errorMessage(e));}};row.append(remove);
        }
        list.append(row);
      }
      if(!result.items.length){const p=document.createElement("p");p.className="muted";p.textContent="No history records on this page.";list.append(p);}
      $("archive-page").textContent=String(archivePage);$("archive-prev").disabled=archivePage<=1;$("archive-next").disabled=!result.has_more;
    }catch(e){$("archive-list").textContent=errorMessage(e);}
  }
  $("extended-history").addEventListener("toggle",()=>{if($("extended-history").open)loadArchive(1)});
  $("archive-prev").onclick=()=>loadArchive(Math.max(1,archivePage-1));
  $("archive-next").onclick=()=>loadArchive(archivePage+1);
  function addBatchScript(value=""){
    const list=$("batch-scripts");if(list.children.length>=10)return;
    const row=document.createElement("div");row.className="batch-script";
    const input=document.createElement("textarea");input.maxLength=20000;input.rows=4;input.required=true;input.placeholder="Narration script";input.setAttribute("aria-label","Batch narration script");input.value=value;
    const remove=document.createElement("button");remove.type="button";remove.textContent="Remove";remove.onclick=()=>{if(!batchBusy&&list.children.length>1){row.remove();$("batch-add").disabled=false}};
    row.append(input,remove);list.append(row);$("batch-add").disabled=list.children.length>=10;
  }
  $("batch-open").onclick=()=>{
    if(!entitlement?.batch_generation)return;
    if(!voiceById(state.voice)){switchTab("settings");openVoicePicker(true);return}
    $("batch-voice").textContent="Voice: "+voiceById(state.voice).name;
    if(!$("batch-scripts").children.length)addBatchScript($("script").value);
    $("batch-dialog").showModal();
  };
  $("batch-add").onclick=()=>{if(!batchBusy)addBatchScript()};
  $("batch-cancel").onclick=()=>{if(!batchBusy)$("batch-dialog").close()};
  $("batch-dialog").addEventListener("cancel",e=>{if(batchBusy)e.preventDefault()});
  $("batch-form").onsubmit=async e=>{
    e.preventDefault();if(batchBusy||state.submitting||!entitlement?.batch_generation)return;
    if(!voiceById(state.voice)){toast("Choose a voice first.");return}
    const fields=[...$("batch-scripts").querySelectorAll("textarea")],scripts=fields.map(x=>x.value.trim());
    if(!scripts.length||scripts.length>10||scripts.some(x=>!x||Array.from(x).length>20000)){$("batch-message").textContent="Enter 1–10 valid scripts.";return}
    const controls={...state.controls},key=JSON.stringify([scripts,state.voice,controls]);
    if(!batchPending||batchPending.key!==key)batchPending={key,items:scripts.map(script=>({script,voice_id:state.voice,...controls,request_id:crypto.randomUUID()}))};
    batchBusy=true;state.submitting=true;updateEditor();$("batch-submit").disabled=true;$("batch-add").disabled=true;fields.forEach(f=>f.disabled=true);
    try{
      const result=await api("/jobs/batch",json("POST",{items:batchPending.items}));
      batchPending=null;$("batch-scripts").replaceChildren();$("batch-dialog").close();state.page=1;state.selected.clear();switchTab("history");toast(result.items.length+" narrations queued.");await refreshEntitlement();
    }catch(err){$("batch-message").textContent="Submission not confirmed: "+errorMessage(err);}
    finally{batchBusy=false;state.submitting=false;updateEditor();$("batch-submit").disabled=false;$("batch-add").disabled=$("batch-scripts").children.length>=10;fields.forEach(f=>f.disabled=false);}
  };
  // Obtain the secure cookie before making any private API requests.
  api("/session").then(session=>{if(session.mode==="registered"){if(!session.ok){window.location.replace("/account"+window.location.search);return;} registered=true;document.documentElement.classList.add("registered-workspace");$("registered-nav").hidden=false;api("/marketing/banner").then(d=>{if(d.banner){const el=$("generator-promotion");el.textContent=d.banner.text;el.href=d.banner.destination;el.hidden=false;}}).catch(()=>{});$("edge-nav").textContent="Voice Generator";$("account-link").hidden=false;refreshEntitlement();setInterval(()=>{if(!document.hidden)refreshEntitlement()},10000);}return Promise.allSettled([loadPrefs(),loadCatalog(),api("/groq").then(d=>groqConfigured(d.configured))]);}).catch(e=>{
    state.prefsReady=false;showControls();updateEditor();connection("Workspace unavailable");
    $("settings-error").textContent="Workspace unavailable. Reload to retry: "+errorMessage(e);
    $("settings-error").hidden=false;
  });
})();
