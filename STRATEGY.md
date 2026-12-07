# Arnak Strategy Memo: Pressure-Testing the x402 Repositioning

*June 10, 2026 — honest assessment, not a pitch*

## The question

If Arnak v1's defensible half (intra-org budgeted keys) is commoditized by LiteLLM and the novel half (P2P key sharing) is ToS-radioactive, is "rebuild on x402 rails" actually a better position — or just a different crowded room?

## What the landscape looks like right now

**The payments layer is taken.** x402 is a Linux Foundation standard with Google, Visa, Stripe, AWS, Mastercard, Circle, and Microsoft as members. AWS ships Bedrock AgentCore Payments with policy-based spend controls. Fireblocks launched an agentic payments suite. You will not out-build these on moving money.

**The delegation/mandate layer is being standardized too.** Google's AP2 carries signed Intent/Cart/Payment mandates as W3C Verifiable Credentials — "user delegated this agent up to $200 for X" — with 60+ partners including PayPal, Amex, Adyen, Worldpay. That is uncomfortably close to Arnak's "Compute Entitlement" concept, generalized and backed by Google.

**The agent identity layer has funded startups.** Skyfire ("The Agent Trust Stack") does agent identity + funded spending accounts + caps. Nekuda, PayOS, Nevermined, and Kustodia (escrow) crowd adjacent niches. ERC-8004 is emerging as an on-chain agent identity standard.

## So is the pivot dead?

No — but the wedge is narrower than "entitlement layer for the agent economy." Here's what nobody in that list actually does:

**1. Compute-native semantics.** AP2/Skyfire/x402 move *dollars*. None of them understand tokens-per-minute, model allowlists, context-window budgets, or provider rate-limit tiers. "Delegate 5M Claude tokens, gpt-class models only, throttled to my Tier-3 limits, expiring in 30 days" is a different object than "spend up to $500." The Traffic Shaper and unit-metering in the PRD are real differentiation *if* the unit is compute, not currency.

**2. The bridge between today's reality and the x402 future.** Enterprises hold provider accounts with negotiated rate limits and committed spend. They cannot pay vendors' inference bills via USDC micropayments — procurement and accounting don't work that way. A delegation layer that works on *existing provider accounts today* and can settle over x402/AP2 rails *later* serves the actual 2026 buyer.

**3. Cross-org trust with audit.** LiteLLM is single-org by design; self-hosting it doesn't solve "I need to verify this external agency's agent, cap it, watch it live, and produce a compliance log." The Identity Registry is the durable asset — proxies are commodities, registries compound.

## Strategic recommendation

Keep the PRD's architecture but change one word in the positioning: Arnak is not a *payments* or *key-sharing* company, it's a **compute entitlement registry** — and make the delegation token format AP2-compatible (Verifiable Credential mandates) from day one rather than inventing a bespoke signature scheme long-term. Riding the standard beats fighting it; being "the compute-specific mandate type for AP2/x402" is a position a small team can own.

Drop the consumer P2P epic from the company thesis. Keep it as a demo — "text compute to a classmate" is great marketing — but the business is B2B cross-org delegation, where ToS risk is manageable (org admins delegating their own assets with audit trails is defensible IAM) and willingness-to-pay exists.

## Kill criteria (decide by end of Sprint 2)

- If 10–15 discovery calls show enterprises are satisfied self-hosting LiteLLM + sharing virtual keys with vendors manually → the pain isn't acute; stop or pivot fully to x402-native.
- If Anthropic/OpenAI announce cross-org delegation natively (watch Workload Identity Federation's roadmap — it's one step away) → the proxy business dies; only the multi-provider registry survives. Decide if that's enough.
- If AP2 ships a compute/usage mandate type with a reference gateway → join that ecosystem immediately rather than competing.

## Sources

- [AP2 announcement — Google Cloud](https://cloud.google.com/blog/products/ai-machine-learning/announcing-agents-to-payments-ap2-protocol)
- [AP2 protocol docs](https://ap2-protocol.org/)
- [Skyfire — Agent Trust Stack](https://skyfire.xyz/)
- [Agentic payments compared: ACP, AP2, x402 — Orium](https://orium.com/blog/agentic-payments-acp-ap2-x402)
- [AWS on x402 agentic commerce](https://aws.amazon.com/blogs/industries/x402-and-agentic-commerce-redefining-autonomous-payments-in-financial-services/)
- [Fireblocks joins x402 Foundation](https://www.prnewswire.com/news-releases/fireblocks-joins-x402-foundation-launches-agentic-payments-suite-302777251.html)
- [LiteLLM virtual keys](https://docs.litellm.ai/docs/proxy/virtual_keys)
- [Anthropic Workload Identity Federation analysis](https://aembit.io/blog/anthropic-workload-identity-federation-what-it-gets-right-and-what-it-still-doesnt-solve/)
