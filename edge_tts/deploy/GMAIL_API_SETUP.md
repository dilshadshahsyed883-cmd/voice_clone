# Gmail API mail delivery setup

Edge TTS supports Gmail API delivery for account verification and password recovery.
This is separate from Google Sign-In: the web Client ID used by the browser does not
grant the server permission to send email. The server needs an OAuth refresh token
authorized for the Gmail `gmail.send` scope.

## Google Cloud setup

1. In the Google Cloud project used for Edge TTS, enable the **Gmail API**.
2. Configure the OAuth consent screen and add the scope
   `https://www.googleapis.com/auth/gmail.send`.
3. Use an OAuth 2.0 client appropriate for the server-side authorization flow.
   Keep its client secret private.
4. Complete an authorization-code flow with offline access and explicit consent,
   requesting only `gmail.send`. Exchange the code at Google's token endpoint and
   retain the returned refresh token. Do not paste client secrets or refresh tokens
   into chat, GitHub, shell history, or browser JavaScript.
5. Ensure the authorized Google mailbox matches `EDGE_TTS_GMAIL_FROM` (or is an
   authorized Gmail send-as alias).

## Server environment

Set these values in the root-owned production environment file, mode 0600:

- `EDGE_TTS_MAIL_PROVIDER=gmail_api`
- `EDGE_TTS_GMAIL_CLIENT_ID`
- `EDGE_TTS_GMAIL_CLIENT_SECRET`
- `EDGE_TTS_GMAIL_REFRESH_TOKEN`
- `EDGE_TTS_GMAIL_FROM`

The refresh token and client secret are credentials. Never commit them. Keep
`EDGE_TTS_GOOGLE_CLIENT_ID` for browser Google Sign-In; it is a separate setting,
even if both flows use credentials from the same Google Cloud OAuth client.

## Delivery behavior

For each verification or password-recovery email, the server exchanges the
refresh token for a short-lived access token and submits the message through
`users.messages.send`. OAuth tokens and message contents are never logged.
A delivery failure keeps the public account response generic to avoid account
enumeration; operators should monitor the server log's generic delivery warning.

Do not enable registered mode until a real delivery test, password recovery test,
account migration review, maintenance gate, backup and rollback approval have
been completed. This transport implementation alone does not authorize a live
registered-mode cutover.
