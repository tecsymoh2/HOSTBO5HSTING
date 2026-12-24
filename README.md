# BOT HOST
1. Push this folder to GitHub and import it in Vercel.
2. In Vercel > Storage, add Upstash Redis (free). It keeps orders and templates.
3. Add the variables from .env.example (KV_REST_API_URL/TOKEN also work), then redeploy.
4. In the TechLand dashboard set the webhook to https://YOUR-SITE/api/webhook
5. Bots load from your Martian Host account. In /admin, set prices, hide bots or add a missing GitHub URL.
Your Martian Host account needs credits for the deployments.
