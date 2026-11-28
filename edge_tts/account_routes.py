"""Account HTTP routes, mounted only in registered mode."""
from fastapi import Request, HTTPException, Query
from typing import Literal
from . import manual_payments as payments
from fastapi.responses import FileResponse, JSONResponse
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

class Login(Email):
    password:str=Field(min_length=1,max_length=128)
    remember:bool=False
    otp:str=Field(default="",max_length=6)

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

    @app.post("/api/account/register",status_code=202)
    def register(body:Register):
        accounts().register(body.name,body.email,body.password)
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
        return FileResponse(web/"finance.html",media_type="text/html",headers={"Cache-Control":"no-store"})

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
