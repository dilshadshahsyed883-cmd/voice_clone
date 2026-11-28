(()=>{"use strict";
const $=id=>document.getElementById(id);let mode="login",busy=false;
const tell=s=>$("message").textContent=s;
async function api(path,body){const options={cache:"no-store",headers:{Accept:"application/json"}};if(body!==undefined){options.method="POST";options.headers["Content-Type"]="application/json";options.body=JSON.stringify(body)}const r=await fetch("/api/"+path,options);let result={};try{result=await r.json()}catch(_){}if(!r.ok)throw Error(typeof result.detail==="string"?result.detail:"Request failed ("+r.status+")");return result}
function show(next){mode=next;const login=mode==="login",reg=mode==="register",verify=mode==="verify",recover=mode==="recover";
$("heading").textContent=login?"Sign in":reg?"Create account":verify?"Verify email":"Reset password";
$("name-row").hidden=!reg;$("email-row").hidden=false;$("password-row").hidden=verify;$("otp-row").hidden=!login;$("remember-row").hidden=!login;$("token-row").hidden=!(verify||recover);$("request").hidden=!(verify||recover);
$("password").autocomplete=login?"current-password":"new-password";$("password").minLength=login?1:12;
$("submit").textContent=login?"Sign in":reg?"Register":verify?"Verify code":"Reset password";
$("request").textContent=verify?"Send verification code":"Send recovery code";
$("name").required=reg;$("email").required=login||reg;$("password").required=!verify;$("token").required=verify||recover;
$("password").value="";$("otp").value="";$("token").value="";tell("");}
document.querySelectorAll("[data-mode]").forEach(b=>b.onclick=()=>{if(!busy)show(b.dataset.mode)});
async function action(fn){if(busy)return;busy=true;$("submit").disabled=true;$("request").disabled=true;try{await fn()}catch(e){tell(e.message)}finally{busy=false;$("submit").disabled=false;$("request").disabled=false}}
$("form").onsubmit=e=>{e.preventDefault();action(async()=>{let email=$("email").value,password=$("password").value,token=$("token").value.trim(),result;
if(mode==="login"){await api("account/login",{email,password,remember:$("remember").checked,otp:$("otp").value});location.replace("/");return}
if(mode==="register"){result=await api("account/register",{name:$("name").value,email,password});show("verify")}
else if(mode==="verify"){result=await api("account/verification/confirm",{token});show("login")}
else{result=await api("account/password/reset",{token,password});show("login")}
tell(result.message)})};
$("request").onclick=()=>action(async()=>{if(!$("email").value){tell("Enter your email address.");return}const result=await api(mode==="verify"?"account/verification/request":"account/password/request",{email:$("email").value});tell(result.message)});
$("logout").onclick=()=>action(async()=>{await api("account/logout",{});location.replace("/account")});
show("login");api("session").then(async s=>{if(s.mode!=="registered"){location.replace("/");return}if(s.ok&&s.account){$("profile").hidden=false;$("auth").hidden=true;$("identity").textContent=s.account.name+" · "+s.account.email;$("plan").textContent="Current plan: "+s.account.plan;$("referral").textContent="Referral code: "+s.account.referral_code;const sub=await api("subscription");$("plan").textContent="Current plan: "+sub.plan+" · PKR "+sub.monthly_price_pkr+"/month";$("usage").textContent="Used: "+sub.characters_used.toLocaleString()+" · Reserved: "+sub.characters_reserved.toLocaleString()+" · Remaining: "+(sub.characters_remaining===null?"Unlimited (fair use)":sub.characters_remaining.toLocaleString());$("billing-cycle").textContent=(sub.plan==="FREE"?"Cycle resets: ":"Paid access expires: ")+new Date(sub.cycle_end*1000).toLocaleDateString();if(sub.scheduled_plan){$("scheduled-plan").textContent="Next plan: "+sub.scheduled_plan.plan+" on "+new Date(sub.scheduled_plan.period_start*1000).toLocaleDateString()}$("finance-link").hidden=s.account.role!=="admin";const history=await api("account/payments");for(const p of history.items){const li=document.createElement("li");li.textContent=p.plan+" · Rs. "+p.amount_pkr+" · "+p.status+" · "+new Date(p.confirmed_at*1000).toLocaleDateString();$("payment-history").append(li)}}}).catch(e=>tell(e.message));
})();