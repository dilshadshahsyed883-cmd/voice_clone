"""Account HTTP routes, mounted only in registered mode."""
from fastapi import Request, HTTPException, Query
from typing import Literal
from uuid import UUID
from urllib.parse import urlencode
from . import rewards, marketing
from . import manual_payments as payments
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from .accounts import COOKIE, Invalid, Denied, Throttled
from .sessions import COOKIE_NAME

class Strict(BaseModel):
    model_config=ConfigDict(extra="forbid")

class Email(Strict):
    email:str=Field(min_length=3,max_length=254)

class Register(Email):
    name:str=Field(min_length=1,max_length=100)
    password:str=Field(min_length=12,max_length=128)
    attribution_kind:Literal["referral","affiliate"]|None=None
    attribution_code:str|None=Field(default=None,max_length=64)
    utm_source:str|None=Field(default=None,max_length=64)
    utm_campaign:str|None=Field(default=None,max_length=64)

class Login(Email):
    password:str=Field(min_length=1,max_length=128)
    remember:bool=False
    otp:str=Field(default="",max_length=6)

class GoogleLogin(Strict):
    credential:str=Field(min_length=100,max_length=8192)
    attribution_kind:Literal["referral","affiliate"]|None=None
    attribution_code:str|None=Field(default=None,max_length=64)
    utm_source:str|None=Field(default=None,max_length=64)
    utm_campaign:str|None=Field(default=None,max_length=64)

class Code(Strict):
    token:str=Field(min_length=43,max_length=43)

class Reset(Code):
    password:str=Field(min_length=12,max_length=128)

class ManualPayment(Strict):
    email:str=Field(min_length=3,max_length=254)
    plan:Literal["PLUS","PRO"]
    amount_pkr:int=Field(strict=True,ge=1,le=1500)
    method:Literal["bank","jazzcash","easypaisa","other"]
    reference:str=Field(min_length=3,max_length=120)
    receipt_confirmed:bool=Field(strict=True)

class Reversal(Strict):
    kind:Literal["refunded","chargeback"]
    reference:str=Field(min_length=3,max_length=120)

class ProfileUpdate(Strict):
    name:str=Field(min_length=1,max_length=100)

class AffiliateApply(Strict):
    channel:str=Field(min_length=1,max_length=100)
    profile_url:str=Field(min_length=1,max_length=500)
    contact:str=Field(min_length=1,max_length=200)

class AffiliateReview(Strict):
    status:Literal["approved","rejected","suspended"]

class ReferralBlock(Strict):
    blocked:bool=Field(strict=True)

class CommissionReview(Strict):
    decision:Literal["approved","rejected"]

class WithdrawalRequest(Strict):
    amount_minor:int=Field(strict=True,ge=50000,le=100000000)
    method:Literal["bank","jazzcash","easypaisa"]
    request_id:UUID

class WithdrawalReview(Strict):
    decision:Literal["approved","rejected","paid"]
    reference:str=Field(default="",max_length=120)

class Campaign(Strict):
    slug:str=Field(min_length=1,max_length=64)
    source:str=Field(min_length=1,max_length=64)
    title:str=Field(min_length=1,max_length=120)
    enabled:bool=Field(strict=True)

class Banner(Strict):
    text:str=Field(min_length=1,max_length=240)
    destination:str=Field(max_length=100)
    enabled:bool=Field(strict=True)
    starts_at:int=Field(strict=True,ge=0,le=4102444800)
    ends_at:int=Field(strict=True,ge=0,le=4102444800)

class Suspend(Strict):
    suspended:bool=Field(strict=True)

def install(app,get_accounts,web):
    def accounts():
        service=get_accounts()
        if service is None:
            raise HTTPException(503,"Account service unavailable")
        return service

    def current(request,admin=False):
        user=accounts().session(request.cookies.get(COOKIE))
        if user is None:
            raise HTTPException(401,"Sign in required")
        if admin and user["role"]!="admin":
            raise HTTPException(403,"Administrator access required")
        return user

    @app.exception_handler(Invalid)
    async def invalid(request,error):
        return JSONResponse({"detail":str(error)},status_code=400)

    @app.exception_handler(Denied)
    async def denied(request,error):
        return JSONResponse({"detail":str(error)},status_code=401)

    @app.exception_handler(Throttled)
    async def throttled(request,error):
        return JSONResponse({"detail":str(error)},status_code=429)

    @app.get("/account")
    def account_page():
        return FileResponse(web/"account.html",media_type="text/html")

    google_nonce_cookie="__Host-edge_google_nonce"

    @app.get("/api/account/google/config")
    def google_config():
        import os
        client_id=os.environ.get("EDGE_TTS_GOOGLE_CLIENT_ID","").strip()
        if not client_id:
            return JSONResponse({"enabled":False},headers={"Cache-Control":"no-store"})
        nonce=accounts().issue_google_nonce()
        response=JSONResponse({"enabled":True,"client_id":client_id,"nonce":nonce},
                               headers={"Cache-Control":"no-store"})
        response.set_cookie(google_nonce_cookie,nonce,max_age=600,secure=True,httponly=True,
                            samesite="lax",path="/")
        return response

    @app.post("/api/account/google")
    def google_login(body:GoogleLogin,request:Request):
        import os
        client_id=os.environ.get("EDGE_TTS_GOOGLE_CLIENT_ID","").strip()
        if not client_id:
            raise HTTPException(503,"Google Sign-In is not configured")
        nonce=request.cookies.get(google_nonce_cookie,"")
        if not nonce:
            raise HTTPException(401,"Refresh the page and try Google Sign-In again")
        try:
            from google.auth.transport import requests as google_requests
            from google.oauth2 import id_token
            claims=id_token.verify_oauth2_token(body.credential,google_requests.Request(),client_id)
        except Exception as exc:
            import logging
            logging.getLogger("edge_tts.google").warning("Google ID token verification failed: %s",type(exc).__name__)
            raise HTTPException(401,"Google credential could not be verified")
        if claims.get("nonce")!=nonce:
            raise HTTPException(401,"Google sign-in request expired; refresh and try again")
        if claims.get("email_verified") is not True:
            raise HTTPException(401,"Google must verify your email address")
        email=claims.get("email")
        subject=claims.get("sub")
        name=claims.get("name") or claims.get("given_name") or ""
        if not isinstance(email,str) or not isinstance(subject,str):
            raise HTTPException(401,"Google account information is incomplete")
        if not accounts().consume_google_nonce(nonce):
            raise HTTPException(401,"Google sign-in request was already used or expired")
        token,age=accounts().google_login(email,name,subject,body.attribution_kind,
                                          body.attribution_code,body.utm_source,body.utm_campaign)
        response=JSONResponse({"ok":True},headers={"Cache-Control":"no-store"})
        response.set_cookie(COOKIE,token,max_age=age,secure=True,httponly=True,samesite="lax",path="/")
        response.delete_cookie(COOKIE_NAME,path="/",secure=True,httponly=True,samesite="lax")
        response.delete_cookie(google_nonce_cookie,path="/",secure=True,httponly=True,samesite="lax")
        return response

    @app.post("/api/account/register",status_code=202)
    def register(body:Register):
        accounts().register(body.name,body.email,body.password,body.attribution_kind,body.attribution_code,body.utm_source,body.utm_campaign)
        return {"message":"If eligible, a verification code has been sent. Check your email."}

    @app.post("/api/account/verification/request",status_code=202)
    def request_verification(body:Email):
        accounts().request_token(body.email,"verify")
        return {"message":"If eligible, a verification code has been sent."}

    @app.post("/api/account/verification/confirm")
    def verify(body:Code):
        accounts().consume(body.token,"verify")
        return {"message":"Email verified. You may now sign in."}

    @app.post("/api/account/password/request",status_code=202)
    def request_reset(body:Email):
        accounts().request_token(body.email,"reset")
        return {"message":"If eligible, a recovery code has been sent."}

    @app.post("/api/account/password/reset")
    def reset(body:Reset):
        accounts().consume(body.token,"reset",body.password)
        return {"message":"Password changed. Sign in again."}

    @app.post("/api/account/login")
    def login(body:Login,request:Request):
        service=accounts()
        token,age=service.login(body.email,body.password,body.remember,body.otp)
        # Rotate any prior session on this device after a successful login.
        service.logout(request.cookies.get(COOKIE))
        response=JSONResponse({"ok":True})
        response.set_cookie(COOKIE,token,max_age=age,secure=True,httponly=True,samesite="lax",path="/")
        response.delete_cookie(COOKIE_NAME,path="/",secure=True,httponly=True,samesite="lax")
        return response

    @app.get("/api/account/me")
    def me(request:Request):
        return current(request)

    @app.post("/api/account/profile")
    def update_profile(body:ProfileUpdate,request:Request):
        user=current(request)
        return {"name":accounts().update_name(user["id"],body.name)}

    @app.post("/api/account/logout-all")
    def logout_all(request:Request):
        user=current(request)
        accounts().logout_all(user["id"])
        response=JSONResponse({"ok":True})
        response.delete_cookie(COOKIE,path="/",secure=True,httponly=True,samesite="lax")
        response.delete_cookie(COOKIE_NAME,path="/",secure=True,httponly=True,samesite="lax")
        return response

    @app.post("/api/account/logout")
    def logout(request:Request):
        accounts().logout(request.cookies.get(COOKIE))
        response=JSONResponse({"ok":True})
        response.delete_cookie(COOKIE,path="/",secure=True,httponly=True,samesite="lax")
        response.delete_cookie(COOKIE_NAME,path="/",secure=True,httponly=True,samesite="lax")
        return response

    @app.get("/api/admin/session")
    def admin_session(request:Request):
        user=current(request,admin=True)
        return {"id":user["id"],"role":"admin"}

    @app.exception_handler(payments.PaymentError)
    async def payment_error(request,error):
        return JSONResponse({"detail":str(error)},status_code=400)

    @app.exception_handler(payments.PaymentConflict)
    async def payment_conflict(request,error):
        return JSONResponse({"detail":str(error)},status_code=409)

    @app.get("/api/payment/contact")
    def contact():
        return {"method":"manual_whatsapp","number":"+92 344 2277804","url":payments.WHATSAPP_URL,"auto_renewal":False}

    @app.get("/api/account/payments")
    def payment_history(request:Request):
        user=current(request)
        return {"items":payments.user_payments(accounts().store,user["id"])}

    @app.get("/admin/finance")
    def finance_page(request:Request):
        current(request,admin=True)
        return FileResponse(web/"admin.html",media_type="text/html",headers={"Cache-Control":"no-store"})

    @app.get("/api/admin/payments")
    def payment_list(request:Request,page:int=Query(1,ge=1,le=100000),page_size:int=Query(50,ge=1,le=100)):
        actor=current(request,admin=True)
        return payments.admin_payments(accounts().store,actor["id"],page,page_size)

    @app.post("/api/admin/payments/confirm")
    def confirm_payment(body:ManualPayment,request:Request):
        actor=current(request,admin=True)
        return payments.confirm(accounts().store,actor["id"],**body.model_dump())

    @app.post("/api/admin/payments/{payment_id}/reverse")
    def reverse_payment(payment_id:str,body:Reversal,request:Request):
        actor=current(request,admin=True)
        if len(payment_id)!=32: raise HTTPException(404,"Payment not found")
        return payments.reverse(accounts().store,actor["id"],payment_id,**body.model_dump())

    @app.exception_handler(rewards.RewardError)
    async def reward_error(request,error):
        return JSONResponse({"detail":str(error)},status_code=400)

    @app.exception_handler(rewards.RewardConflict)
    async def reward_conflict(request,error):
        return JSONResponse({"detail":str(error)},status_code=409)

    @app.get("/a/{code}")
    def affiliate_entry(code:str):
        valid=False
        if len(code)<=64:
            valid=rewards.affiliate_click(accounts().store,code)
        return RedirectResponse("/account"+("?"+urlencode({"aff":code.upper()}) if valid else ""),status_code=303,headers={"Cache-Control":"no-store"})

    @app.get("/api/account/rewards")
    def reward_dashboard(request:Request):
        user=current(request)
        return rewards.dashboard(accounts().store,user["id"])

    @app.post("/api/account/affiliate",status_code=202)
    def affiliate_apply(body:AffiliateApply,request:Request):
        user=current(request)
        rewards.apply(accounts().store,user["id"],**body.model_dump())
        return {"status":"pending"}

    @app.post("/api/account/withdrawals",status_code=202)
    def withdrawal_request(body:WithdrawalRequest,request:Request):
        user=current(request)
        return rewards.request_withdrawal(accounts().store,user["id"],body.amount_minor,body.method,str(body.request_id))

    @app.get("/api/admin/rewards/{kind}")
    def reward_report(kind:Literal["affiliates","commissions","withdrawals","referrals","audit"],request:Request,page:int=Query(1,ge=1,le=100000),page_size:int=Query(50,ge=1,le=100)):
        actor=current(request,admin=True)
        return rewards.admin_list(accounts().store,actor["id"],kind,page,page_size)

    @app.post("/api/admin/affiliates/{owner}/review")
    def review_affiliate(owner:str,body:AffiliateReview,request:Request):
        actor=current(request,admin=True)
        rewards.affiliate_review(accounts().store,actor["id"],owner,body.status)
        return {"status":body.status}

    @app.post("/api/admin/referrals/{owner}/block")
    def referral_block(owner:str,body:ReferralBlock,request:Request):
        actor=current(request,admin=True)
        rewards.block_referral(accounts().store,actor["id"],owner,body.blocked)
        return {"blocked":body.blocked}

    @app.post("/api/admin/commissions/{payment_id}/review")
    def commission_review(payment_id:str,body:CommissionReview,request:Request):
        actor=current(request,admin=True)
        rewards.review_commission(accounts().store,actor["id"],payment_id,body.decision)
        return {"status":body.decision}

    @app.post("/api/admin/withdrawals/{withdrawal_id}/review")
    def withdrawal_review(withdrawal_id:str,body:WithdrawalReview,request:Request):
        actor=current(request,admin=True)
        return rewards.review_withdrawal(accounts().store,actor["id"],withdrawal_id,body.decision,body.reference)

    @app.get("/admin")
    def admin_page(request:Request):
        current(request,admin=True)
        return FileResponse(web/"admin.html",media_type="text/html",headers={"Cache-Control":"no-store"})

    @app.get("/api/admin/overview")
    def admin_overview(request:Request):
        actor=current(request,admin=True)
        return marketing.overview(accounts().store,actor["id"])

    @app.get("/api/admin/users")
    def admin_users(request:Request,page:int=Query(1,ge=1,le=100000),page_size:int=Query(50,ge=1,le=100),q:str=Query("",max_length=254)):
        actor=current(request,admin=True)
        return marketing.users(accounts().store,actor["id"],page,page_size,q)

    @app.post("/api/admin/users/{owner}/suspend")
    def admin_suspend(owner:str,body:Suspend,request:Request):
        actor=current(request,admin=True)
        marketing.suspend(accounts().store,actor["id"],owner,body.suspended)
        return {"suspended":body.suspended}

    @app.get("/api/admin/audit")
    def admin_audit(request:Request,page:int=Query(1,ge=1,le=100000),page_size:int=Query(50,ge=1,le=100)):
        actor=current(request,admin=True)
        return marketing.audit_page(accounts().store,actor["id"],page,page_size)

    @app.get("/api/admin/export/{kind}")
    def export(kind:Literal["payments","commissions","withdrawals","users"],request:Request):
        actor=current(request,admin=True)
        content=marketing.csv_report(accounts().store,actor["id"],kind)
        return Response(content,media_type="text/csv",headers={"Content-Disposition":'attachment; filename="'+kind+'.csv"'})

    @app.get("/api/admin/marketing")
    def marketing_report(request:Request,page:int=Query(1,ge=1,le=100000),page_size:int=Query(50,ge=1,le=100)):
        actor=current(request,admin=True)
        return marketing.campaigns(accounts().store,actor["id"],page,page_size)

    @app.post("/api/admin/marketing/campaign")
    def campaign(body:Campaign,request:Request):
        actor=current(request,admin=True)
        marketing.save_campaign(accounts().store,actor["id"],**body.model_dump())
        return {"ok":True}

    @app.post("/api/admin/marketing/banner")
    def banner(body:Banner,request:Request):
        actor=current(request,admin=True)
        marketing.save_banner(accounts().store,actor["id"],**body.model_dump())
        return {"ok":True}

    @app.get("/api/marketing/banner")
    def active_banner():
        return {"banner":marketing.public_banner(accounts().store)}

    @app.get("/landing")
    @app.get("/pricing")
    @app.get("/refer")
    @app.get("/affiliate")
    def marketing_page(utm_source:str|None=Query(None,max_length=64),utm_campaign:str|None=Query(None,max_length=64)):
        marketing.visit(accounts().store,utm_source,utm_campaign)
        return FileResponse(web/"landing.html",media_type="text/html",headers={"Cache-Control":"no-store"})
