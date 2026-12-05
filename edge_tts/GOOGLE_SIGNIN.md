# Edge TTS — Google Sign-In setup

Google Sign-In uses Google Identity Services (GIS) with a server-verified OpenID Connect ID token. It authenticates a Google account only; it does not request access to the user's Gmail inbox or other Google APIs.

## Google Cloud configuration

1. Open the [Google Cloud Console](https://console.cloud.google.com/).
2. Create or select a project.
3. Open **Google Auth Platform → Branding** and set the application name, support email and authorized domain.
4. Open **Google Auth Platform → Clients → Create client**.
5. Choose **Web application**.
6. Add these Authorized JavaScript origins:
   - Production: `https://edge.scenebuilder.online`
   - Local development, if used: `http://localhost:18875`
7. Save and copy the **Client ID**.

The current GIS popup/credential flow does not require a redirect URI or a client secret. Never put a client secret in browser code or commit credentials to Git.

## Server configuration

Set the Client ID in the private Edge service environment:

```ini
EDGE_TTS_GOOGLE_CLIENT_ID=YOUR_WEB_CLIENT_ID.apps.googleusercontent.com
```

Keep the value in the server's root-owned environment file. The Client ID is public configuration, but the server must still verify every ID token against that exact audience. The app uses a short-lived, one-time nonce cookie and verifies Google's signature, issuer, audience, expiry, nonce and verified-email claim before creating a session.

This branch is a source candidate only. The current registered-mode production cutover is held by the separate Phase 08 security/release gates; do not deploy or enable registered mode from this branch. Once that release hold is cleared, the guarded environment validator accepts this optional Client ID. Never edit the live service directly.

## OAuth consent and publishing

The app requests only the standard identity claims needed for sign-in (openid, email and profile). Do not add Gmail API scopes. While the OAuth app is in Testing, add the intended Google accounts as test users. Before public launch, complete the Google Auth Platform publishing/verification steps applicable to the project's audience and branding.

## Account behavior

- First Google sign-in creates a verified FREE account.
- A Google account with the same verified email as an existing Edge account links to that account instead of creating a duplicate.
- Google sign-in does not bypass administrator authenticator-code (TOTP) login.
- A Google-only account can set a password later through the existing verified-email password-reset flow.
- Existing email/password registration and verification remain available.
