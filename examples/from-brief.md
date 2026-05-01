# Sample brief: Next.js storefront launch

We're launching a new Next.js storefront on Apr 15. The marketing team needs analytics in place before launch so we can measure the campaign properly. Please get GA4 set up in our existing GTM container `GTM-EXAMPLE` using measurement ID `G-EXAMPLE123`.

The events we care about are: `page_view` (the standard built-in one is fine), `sign_up` when a visitor creates an account, a `view_pricing` button click that fires only on the pricing page (`/pricing`), `purchase` when an order completes, and `add_to_cart`. The site is a single-page app (Next.js with client-side routing), so make sure history changes count as new page views.

We also need basic consent mode set up — default deny analytics until the user accepts the cookie banner. Ads consent is not relevant yet because we aren't running paid traffic on day one. Once consent is granted in the banner, GA4 should start tracking normally.

Don't publish the container yet — we want to QA in preview mode first. Just leave the workspace dirty and we'll publish from the GTM UI after sign-off.

---

## How to use this brief with Claude

1. Clone the `GTAG-Manager` repo on your local machine.
2. Complete the first-run checklist in `CLAUDE.md` (Google Cloud project, OAuth client, `.env`, `gtm-agent auth`).
3. Open Claude Code in the repo directory.
4. Paste the brief above (everything from "We're launching" down to "after sign-off") into the Claude Code session.

Claude will follow the runbook in `CLAUDE.md`: ask the clarifying questions in section 4, generate `./generated-spec.yaml` from `examples/ga4-ecommerce.yaml`, run `gtm-agent plan`, show you the diff, ask for confirmation, then run `gtm-agent apply`. Because this brief explicitly says "don't publish yet", Claude will leave the workspace unpublished — you can verify in GTM Preview, then publish manually from the GTM UI when ready.
