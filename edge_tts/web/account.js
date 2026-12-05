(()=>{"use strict";
const $=id=>document.getElementById(id);let mode="login",busy=false;
const tell=s=>$("message").textContent=s;
const params=new URLSearchParams(location.search);
const attribution=[...params].find(([k,v])=>["ref","aff"].includes(k)&&/^[A-Za-z0-9]{1,64}$/.test(v));
if(attribution){$("attribution-note").hidden=false;$("attribution-note").textContent="Invitation detected. It applies only when you register a new account.";}
async function api(path,body){const options={cache:"no-store",headers:{Accept:"application/json"}};if(body!==undefined){options.method="POST";options.headers["Content-Type"]="application/json";options.body=JSON.stringify(body)}const r=await fetch("/api/"+path,options);let result={};try{result=await r.json()}catch(_){}if(!r.ok)throw Error(typeof result.detail==="string"?result.detail:"Request failed ("+r.status+")");return result}
function show(next){mode=next;const login=mode==="login",reg=mode==="register",verify=mode==="verify",recover=mode==="recover";$("google-auth").hidden=!(googleEnabled&&(login||reg));
$("heading").textContent=login?"Sign in":reg?"Create account":verify?"Verify email":"Reset password";
$("name-row").hidden=!reg;$("email-row").hidden=false;$("password-row").hidden=verify;$("otp-row").hidden=!login;$("remember-row").hidden=!login;$("token-row").hidden=!(verify||recover);$("request").hidden=!(verify||recover);
$("password").autocomplete=login?"current-password":"new-password";$("password").minLength=login?1:12;
$("submit").textContent=login?"Sign in":reg?"Register":verify?"Verify code":"Reset password";
$("request").textContent=verify?"Send verification code":"Send recovery code";
$("name").required=reg;$("email").required=login||reg;$("password").required=!verify;$("token").required=verify||recover;
$("password").value="";$("otp").value="";$("token").value="";tell("");}
document.querySelectorAll("[data-mode]").forEach(b=>b.onclick=()=>{if(!busy)show(b.dataset.mode)});
async function action(fn,report=tell){if(busy)return;busy=true;const buttons=[...document.querySelectorAll("form button[type=submit]")];buttons.forEach(b=>b.disabled=true);$("request").disabled=true;try{await fn()}catch(e){report(e.message)}finally{busy=false;buttons.forEach(b=>b.disabled=false);$("request").disabled=false}}
$("form").onsubmit=e=>{e.preventDefault();action(async()=>{let email=$("email").value,password=$("password").value,token=$("token").value.trim(),result;
if(mode==="login"){await api("account/login",{email,password,remember:$("remember").checked,otp:$("otp").value});location.replace("/");return}
if(mode==="register"){result=await api("account/register",{name:$("name").value,email,password,...(attribution?{attribution_kind:attribution[0]==="ref"?"referral":"affiliate",attribution_code:attribution[1]}:{}),...Object.fromEntries(["utm_source","utm_campaign"].filter(k=>/^[a-z0-9][a-z0-9_-]{0,63}$/.test(params.get(k)||"")).map(k=>[k,params.get(k)]))});show("verify")}
else if(mode==="verify"){result=await api("account/verification/confirm",{token});show("login")}
else{result=await api("account/password/reset",{token,password});show("login")}
tell(result.message)})};
$("request").onclick=()=>action(async()=>{if(!$("email").value){tell("Enter your email address.");return}const result=await api(mode==="verify"?"account/verification/request":"account/password/request",{email:$("email").value});tell(result.message)});
$("logout").onclick=()=>action(async()=>{await api("account/logout",{});location.replace("/account")});

const rewardsTell=s=>$("rewards-message").textContent=s, subTell=s=>$("subscription-message").textContent=s, settingsTell=s=>$("settings-message").textContent=s;
const rupees=n=>"Rs. "+(n/100).toLocaleString("en-PK",{maximumFractionDigits:2}), chars=n=>Number(n).toLocaleString(), date=n=>new Date(n*1000).toLocaleDateString();
let account=null, usagePage=1, withdrawalPending=null, workspaceTab="subscription";
function stats(id,items){const el=$(id);el.replaceChildren();for(const [label,value] of items){const box=document.createElement("div");box.className="stat-cell";const name=document.createElement("span");name.className="muted";name.textContent=label;const val=document.createElement("strong");val.textContent=value;box.append(name,val);el.append(box)}}
function table(id,rows,empty,columns){const tbody=$(id);tbody.replaceChildren();if(!rows.length){const tr=document.createElement("tr"),td=document.createElement("td");td.colSpan=columns;td.textContent=empty;td.className="muted";tr.append(td);tbody.append(tr);return}for(const row of rows){const tr=document.createElement("tr");for(const value of row){const td=document.createElement("td");td.textContent=value;tr.append(td)}tbody.append(tr)}}
function activateTab(tab){workspaceTab=["subscription","rewards","settings"].includes(tab)?tab:"subscription";document.querySelectorAll("[data-workspace-view]").forEach(p=>p.hidden=p.id!=="view-"+workspaceTab);document.querySelectorAll("[data-workspace-tab]").forEach(a=>{const selected=a.dataset.workspaceTab===workspaceTab;a.classList.toggle("nav-active",selected);if(selected)a.setAttribute("aria-current","page");else a.removeAttribute("aria-current")});}
function rewardTab(tab){document.querySelectorAll("[data-reward-tab]").forEach(b=>b.setAttribute("aria-selected",String(b.dataset.rewardTab===tab)));for(const key of ["referral","affiliate","wallet"])$("reward-"+key).hidden=key!==tab}
document.querySelectorAll("[data-reward-tab]").forEach(b=>b.onclick=()=>rewardTab(b.dataset.rewardTab));
async function loadUsage(page=1){const result=await api("subscription/usage?page="+page);usagePage=result.page;table("usage-history",result.items.map(x=>[date(x.created_at),x.plan,chars(x.characters),x.status]),"No character usage yet.",4);$("usage-page").textContent=usagePage;$("usage-prev").disabled=usagePage<=1;$("usage-next").disabled=!result.has_more;}
$("usage-prev").onclick=()=>action(()=>loadUsage(usagePage-1),subTell);$("usage-next").onclick=()=>action(()=>loadUsage(usagePage+1),subTell);
function renderPlans(plans,current){const el=$("plan-grid");el.replaceChildren();for(const plan of plans){const card=document.createElement("article");card.className="workspace-panel plan-card"+(plan.id===current?" current-plan":"");const title=document.createElement("h2");title.textContent=plan.id;const price=document.createElement("strong");price.className="plan-price";price.textContent="Rs. "+plan.price_pkr.toLocaleString();const period=document.createElement("span");period.className="muted";period.textContent="/ month";const list=document.createElement("ul");for(const f of [plan.quota===null?"Unlimited monthly characters (fair use)":chars(plan.quota)+" characters/month",plan.id==="FREE"?"Basic voices":"Full voice library",plan.id==="PRO"?"Highest queue priority":plan.id==="PLUS"?"Priority queue":"Standard queue","MP3 downloads",plan.audio_hours+"-hour audio access",plan.history_days?plan.history_days+"-day extended history":"Recent history",...(plan.batch?["Batch generation"]:[])]){const li=document.createElement("li");li.textContent=f;list.append(li)}
card.append(title,price,period,list);
if(plan.id===current){const status=document.createElement("span");status.className="plan-current-label";status.textContent="Current plan";card.append(status)}
if(plan.id!=="FREE"){const buy=document.createElement("a");buy.className="support-whatsapp buy-button";buy.href="https://wa.me/923442277804?text="+encodeURIComponent("Hello, I want to "+(plan.id===current?"renew":"buy")+" Edge TTS "+plan.id);buy.target="_blank";buy.rel="noopener noreferrer";buy.textContent=plan.id===current?"Renew on WhatsApp":"Buy on WhatsApp";card.append(buy)}
el.append(card)}}
async function loadSubscription(){
 const [sub,catalog,payments]=await Promise.all([api("subscription"),api("plans"),api("account/payments")]);
 $("header-plan").textContent=sub.plan;$("plan").textContent=sub.plan+" · Rs. "+sub.monthly_price_pkr+"/month";
 $("billing-cycle").textContent=(sub.plan==="FREE"?"Cycle resets ":"Paid access expires ")+date(sub.cycle_end);
 stats("usage",[["Used",chars(sub.characters_used)],["Reserved",chars(sub.characters_reserved)],["Remaining",sub.characters_remaining===null?"Unlimited":chars(sub.characters_remaining)],["Monthly allowance",sub.character_quota===null?"Unlimited":chars(sub.character_quota)]]);
 $("usage-progress").hidden=sub.character_quota===null;if(sub.character_quota!==null)$("usage-progress").value=Math.min(100,100*(sub.characters_used+sub.characters_reserved)/sub.character_quota);
 $("quota-note").textContent=(sub.character_quota===null?"Fair-use protections apply. ":"No rollover. ")+(sub.referral_bonus_characters?chars(sub.referral_bonus_characters)+" bonus characters included. ":"")+"Audio retention: "+sub.audio_retention_hours+" hours.";
 $("scheduled-plan").textContent=sub.scheduled_plan?"Next plan: "+sub.scheduled_plan.plan+" on "+date(sub.scheduled_plan.period_start):"";
 renderPlans(catalog.plans,sub.plan);
 table("payment-history",payments.items.map(p=>[p.plan,"Rs. "+p.amount_pkr,p.status,date(p.confirmed_at),date(p.period_end)]),"No payments recorded.",5);
 await loadUsage(1);
}
$("refresh-subscription").onclick=()=>action(async()=>{await loadSubscription();subTell("Subscription refreshed.")},subTell);
async function copyLink(id){const el=$(id);if(!el.value)return;try{await navigator.clipboard.writeText(el.value);rewardsTell("Link copied.")}catch(e){el.focus();el.select();rewardsTell("Link selected. Use your device copy command.")}}
$("copy-ref").onclick=()=>copyLink("ref-link");$("copy-aff").onclick=()=>copyLink("affiliate-link");
async function loadRewards(){const d=await api("account/rewards"), af=d.affiliate,w=d.wallet;
 $("referral").textContent=d.referral_enabled?"Referral code: "+d.referral_code:"Referral program suspended.";
 $("ref-link").value=d.referral_enabled?location.origin+"/account?ref="+encodeURIComponent(d.referral_code):"";$("copy-ref").disabled=!d.referral_enabled;
 stats("ref-stats",[["Verified referrals",d.referral.registrations],["Paid customers",d.referral.paid_conversions],["Pending",rupees(d.referral.pending_minor)],["Approved",rupees(d.referral.approved_minor)]]);
 $("affiliate-status").textContent=af.status?"Status: "+af.status:"Not applied";
 $("affiliate-link-row").hidden=!af.code;$("affiliate-link").value=af.code?location.origin+"/a/"+encodeURIComponent(af.code):"";
 $("affiliate-form").hidden=!!af.status&&af.status!=="rejected";
 stats("affiliate-stats",[["Link visits",af.clicks],["Verified signups",af.registrations],["Paid customers",af.paid_conversions],["Pending",rupees(af.pending_minor)],["Approved",rupees(af.approved_minor)]]);
 stats("wallet-stats",[["Available",rupees(w.available_minor)],["Pending",rupees(w.pending_minor)],["Reserved",rupees(w.reserved_minor)],["Paid",rupees(w.paid_minor)]]);
 $("wallet-deficit").hidden=!w.deficit_minor;$("wallet-deficit").textContent=w.deficit_minor?"Wallet deficit: "+rupees(w.deficit_minor):"";
 table("withdrawals",d.withdrawals.map(x=>[x.id,rupees(x.amount_minor),x.method,x.status]),"No withdrawal requests.",4);
}
$("refresh-rewards").onclick=()=>action(async()=>{await loadRewards();rewardsTell("Rewards refreshed.")},rewardsTell);
$("affiliate-form").onsubmit=e=>{e.preventDefault();action(async()=>{await api("account/affiliate",{channel:$("channel").value,profile_url:$("profile-url").value,contact:$("contact").value});await loadRewards();rewardsTell("Application submitted for review.")},rewardsTell)};
$("withdrawal-form").onsubmit=e=>{e.preventDefault();action(async()=>{const amount_minor=Number($("withdrawal-amount").value)*100,method=$("withdrawal-method").value,key=JSON.stringify([amount_minor,method]);if(!withdrawalPending||withdrawalPending.key!==key)withdrawalPending={key,request_id:crypto.randomUUID()};await api("account/withdrawals",{amount_minor,method,request_id:withdrawalPending.request_id});withdrawalPending=null;$("withdrawal-amount").value="";await loadRewards();rewardsTell("Withdrawal requested. No funds have been sent.")},rewardsTell)};
function fillProfile(){ $("identity").textContent="Verified account";$("profile-name").value=account.name;$("profile-email").value=account.email;$("finance-link").hidden=account.role!=="admin";}
$("profile-form").onsubmit=e=>{e.preventDefault();action(async()=>{const p=await api("account/profile",{name:$("profile-name").value});account.name=p.name;$("profile-name").value=p.name;settingsTell("Profile saved.")},settingsTell)};
$("send-password-code").onclick=()=>action(async()=>{await api("account/password/request",{email:account.email});$("change-password").hidden=false;settingsTell("If eligible, a password reset code has been sent.")},settingsTell);
$("change-password").onsubmit=e=>{e.preventDefault();action(async()=>{await api("account/password/reset",{token:$("password-code").value.trim(),password:$("new-password").value});location.replace("/account")},settingsTell)};
$("logout-all").onclick=()=>{if(window.confirm("Sign out all devices?"))action(async()=>{await api("account/logout-all",{});location.replace("/account")},settingsTell)};
function theme(value){document.documentElement.dataset.theme=value;$("account-theme").textContent=value==="dark"?"☀":"☾"}
try{theme(localStorage.getItem("edge-theme")||"light")}catch(_){theme("light")}
$("account-theme").onclick=()=>{const next=document.documentElement.dataset.theme==="dark"?"light":"dark";theme(next);try{localStorage.setItem("edge-theme",next)}catch(_){}};
let googleEnabled=false;
async function initGoogle(){
 try{
  const config=await api("account/google/config");
  if(!config.enabled||!window.google||!window.google.accounts||!window.google.accounts.id)return;
  window.google.accounts.id.initialize({client_id:config.client_id,nonce:config.nonce,callback:async response=>{
   await action(async()=>{
    if(!response||!response.credential)throw Error("Google did not return a sign-in credential.");
    await api("account/google",{credential:response.credential,...(attribution?{attribution_kind:attribution[0]==="ref"?"referral":"affiliate",attribution_code:attribution[1]}:{}),...Object.fromEntries(["utm_source","utm_campaign"].filter(k=>/^[a-z0-9][a-z0-9_-]{0,63}$/.test(params.get(k)||"")).map(k=>[k,params.get(k)]))});
    location.replace("/");
   });
  }});
  $("google-signin").replaceChildren();
  window.google.accounts.id.renderButton($("google-signin"),{type:"standard",theme:"outline",size:"large",text:"continue_with",shape:"rectangular",width:320});
  googleEnabled=true;
  $("google-auth").hidden=!(mode==="login"||mode==="register");
 }catch(e){$("google-auth").hidden=true;console.warn("Google Sign-In unavailable:",e.message)}
}
show(attribution||params.get("mode")==="register"?"register":"login");
initGoogle();
api("session").then(async s=>{if(s.mode!=="registered"){location.replace("/");return}if(!s.ok||!s.account)return;account=s.account;
$("profile").hidden=false;$("auth").hidden=true;$("workspace-navigation").hidden=false;$("header-plan").hidden=false;$("header-plan").textContent=account.plan;$("account-layout").classList.add("signed-in");fillProfile();activateTab(new URLSearchParams(location.search).get("tab")||"subscription");
if(workspaceTab==="subscription")await loadSubscription();if(workspaceTab==="rewards")await loadRewards();
}).catch(e=>{tell(e.message);if(workspaceTab==="subscription")subTell(e.message);if(workspaceTab==="rewards")rewardsTell(e.message)});
})();
