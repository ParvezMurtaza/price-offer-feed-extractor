# Phone-Only Launch Checklist (Zero Installs)

Everything in this archive is built, syntax-checked, and unit-tested. Follow these exact steps in your mobile browser (~30–45 minutes) to put it live on the Apify Store and collect payouts automatically.

## 1. Upload Code to GitHub (Mobile Browser)
1. Go to `github.com` → sign in / create a free account → tap **+** → **New repository**.
2. Name it `price-offer-feed-extractor` (Public or Private; Public is easiest to link first).
3. Tap **uploading an existing file** — upload all extracted files from the ZIP **keeping the exact folders** (`.actor/`, `src/`, `Dockerfile`, `requirements.txt`, `README.md`, `INPUT_SAMPLE.json`).
   - *Tip on Android/iOS:* If your mobile file picker flattens folders, use **GitHub's web editor** (tap `.` on the repo page in Desktop Site mode) or use a quick web file uploader / Replit Git push to commit the folder tree cleanly.

## 2. Create & Build the Actor in Apify Console
1. Sign up at `console.apify.com` (switch browser to **Desktop site** mode if controls look cramped).
2. Go to **Actors → Development → Develop new → Empty template** (or Python template).
3. Open the **Source** tab → switch **Source type** from `Web IDE` to **Git repository**.
4. Connect GitHub and paste your repository URL: `https://github.com/<your-username>/price-offer-feed-extractor`.
5. Tap **Save → Build**. Watch the build log until status reads **Succeeded** (base image `apify/actor-python:3.12` is pre-cached, so builds are fast).

## 3. Run Two Live Smoke Tests (Before Publishing)
1. Open the **Input** tab → paste 2–3 real public Shopify/e-commerce product URLs (e.g., an Allbirds or Gymshark product page).
2. Tap **Start** and confirm:
   - Run finishes green in a few seconds on **256 MB RAM**.
   - **Output → Products Overview** shows `title`, `price`, `currency`, `inStock`, `sourceParser`, and `changeStatus: "new"`.
3. Re-run the exact same input once more and confirm `changeStatus: "unchanged"` (proves baseline tracking works!).

## 4. Set Up Pay-Per-Event Pricing & Publish to Apify Store
1. Open the Actor's **Publishing / Monetization** tab.
2. Select **Pay per event (PPE)** (Rental is retired as of October 2026).
3. Configure the two events matching `.actor/pay_per_event.json`:
   - `apify-actor-start` (synthetic — leave default **$0.00005** so Apify covers the first 5 seconds of compute).
   - `product-extracted` (**$0.003** per product extracted = **$3.00 / 1,000 products**, marked as Primary Event).
4. Add categories (**E-commerce**, **Automation** / **Agents**), copy the **README.md** summary, upload a simple clean icon, and click **Publish to Store**.

## 5. Payouts & Bank / Tax Setup (India)
- Apify pays developers **80% of eligible Store revenue** minus platform compute costs (per Actor).
- Invoices generate around the **11th of each month**, auto-approve after ~3 business days if uncontested, and release around the **21st–25th**.
- Minimum payout: **$20** via **PayPal** (or **$100** via bank transfer; check Console for currently supported payout methods and submit basic tax/KYC info inside **Settings → Billing / Payouts**).
- Note: Expect zero guaranteed immediate sales inside 48 hours — organic Apify Store discovery compounds over weeks once the listing is live and reliable.
