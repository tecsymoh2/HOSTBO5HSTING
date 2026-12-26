# BOT HOST launch checklist
1. Vercel variables: MARTIAN_API_KEY, TECHLAND_KEY, TECHLAND_WEBHOOK_SECRET, ADMIN_USERNAME, ADMIN_PASSWORD, SECRET_KEY, CRON_SECRET, Upstash URL and token.
2. Turn on admin 2-step login (ADMIN_TOTP_SECRET) and use a long admin password.
3. TechLand webhook: https://YOUR-SITE/api/webhook
4. Admin > Apps > Import approved Martian apps. Set icons and categories.
5. Admin > Settings: check the payment numbers, rates for TZS and UGX, bonus tiers and legal pages.
6. Test with small amounts: Kenya M-Pesa top-up, a deploy, logs, stop, restart, redeploy; a Tanzania manual deposit and approval.
7. Run /api/cron once by hand (Authorization: Bearer YOUR_CRON_SECRET) and confirm one day's charge.
8. Download a backup from admin every week.
9. Watch Upstash usage (free plan: 500,000 commands a month) and Martian credits.

## Neon Auth (managed sign-up and sign-in)
1. In the Neon Console, open your project, turn on Auth, and copy the Auth URL (it ends in /auth).
2. In Vercel set NEON_AUTH_BASE_URL to that URL, and set SITE_URL to your live address (for example https://your-site.vercel.app).
3. In Neon Console > Auth > Configuration, add your live address (and your custom domain, if any) to the trusted origins. Without this, sign-up fails with a message about the website address.
4. In Neon Console > Auth > Configuration, turn on Verify at sign-up and choose Verification code as the verification method. This makes Neon email 6-digit codes (and send one automatically at sign-up). Password reset also uses codes.
5. Redeploy and open /api/health while signed in to admin: neon_auth should say HTTP 200.
6. Without NEON_AUTH_BASE_URL the site uses its built-in sign-in, so nothing breaks if you remove it.

## Daily coin billing (00:01 Nairobi time)
- The scheduled job in vercel.json runs /api/cron. It only works when CRON_SECRET is set in Vercel and vercel.json is on the main branch. Vercel's free plan can start it up to an hour late.
- As a backup, the first visits after 00:01 also do the billing in small batches, and each user's bots are charged when they open Wallet or My apps. Nobody is charged twice in one day.
- Admin > Overview shows when billing last ran and has a "Run billing now" button.

## Martian developer tool and balance warning
- Admin > developer: submit your own bots to Martian's catalog. Your Martian account must already be an approved developer with a verified email.
- Admin > Overview shows how many days your Martian balance lasts. A Telegram alert is sent from the daily job when it falls to 3 days or less, or if your Martian account has a debt.
