# Signal Consistency: Why Auth and Telemetry Domains Must Follow the Proxy

## The problem

A split-routing rule set that only covers a service's "main" domains
(`claude.ai`, `chatgpt.com`) is not merely incomplete — it is actively
incriminating. When the web/app session exits through a proxy IP while the
same client's authentication, telemetry, or CDN traffic leaves from the real
direct IP, the service observes **one session, two source IPs**. During the
2026 Claude ban wave, community consensus identified this signal
contradiction as one of the primary ban triggers. Missing a routing rule is
worse than having no rule at all, because a consistent direct-only client
looks like a normal user, while a mixed-IP client looks like a proxy user
trying to hide.

Three traffic classes must therefore follow the service through the egress:

1. **Authentication** — e.g. `anthropic.auth0.com`. Login/refresh tokens are
   directly tied to the account session.
2. **Telemetry** — e.g. `o1158394.ingest.us.sentry.io` (Anthropic's Sentry
   organization). Crash/usage beacons carry account or client identifiers and
   are correlated server-side with the session.
3. **CDN** — e.g. `servd-anthropic-website.b-cdn.net`. Static assets are
   fetched in lockstep with page loads; a direct IP on the CDN request
   de-anonymizes the proxied page view.

## The trap: non-brand apexes

The obvious rule `DOMAIN-SUFFIX,anthropic.com` covers none of the examples
above, because they live under **someone else's apex**:

| Host | Real apex | Blanket-matching the apex would also capture |
| --- | --- | --- |
| `anthropic.auth0.com` | `auth0.com` | every Auth0 customer on earth |
| `servd-anthropic-website.b-cdn.net` | `b-cdn.net` | all BunnyCDN customers |
| `anthropic.com.cdn.cloudflare.net` | `cloudflare.net` | Cloudflare CDN customers |
| `o1158394.ingest.us.sentry.io` | `sentry.io` | every Sentry-monitored app |
| `openaiassets.blob.core.windows.net` | `windows.net` | all of Azure |

Routing the whole apex through an AI egress is both wrong (unrelated traffic
leaks into the proxy) and dangerous (it breaks unrelated applications'
geofencing expectations). The only correct shape is the **full host**:
`DOMAIN-SUFFIX,anthropic.auth0.com` matches exactly that host and its
subdomains — never `cdn.auth0.com` or `auth0.com` itself.

## How ai-rulec encodes this

- `known_domains` entries are emitted verbatim as `DOMAIN-SUFFIX,<host>`;
  they are never truncated to their apex. A curated host like
  `anthropic.auth0.com` is therefore safe to list.
- `normalize.SHARED_DOMAINS` marks the shared apexes (`auth0.com`,
  `sentry.io`, `statsigapi.net`, ...). Any domain under one of them is
  flagged `shared`.
- Strict emission excludes `shared_generic` domains — shared-apex hosts
  whose first label carries no service brand (`cdn.auth0.com`,
  `browser-intake-datadoghq.com`). These are shared infrastructure used by
  unrelated applications and must stay direct.
- **The curation escape hatch**: a host explicitly pinned in a service's
  `known_domains` is exempt from `shared_generic` (it keeps the `shared`
  flag for visibility). This is how org-specific telemetry hosts —
  `o1158394.ingest.us.sentry.io` (Anthropic), `o33249.ingest.sentry.io`
  (OpenAI) — reach the output: the organization id embedded in the subdomain
  makes them service-specific even though the first label is not a brand.
  The shared apexes themselves are never curated, so `sentry.io` and
  `auth0.com` stay excluded.

## Judgement calls (and why)

- **Org-specific Sentry ingest hosts: in.** The `o<id>` subdomain is a
  per-customer Sentry organization; proxying it cannot capture anyone else's
  traffic. Evidence: v2fly `data/anthropic`/`data/openai` (`@telemetry`
  lines), loyalsoldier `proxy.txt`, jinxinkai rule sets.
- **Generic Datadog intake hosts (`browser-intake-datadoghq.com`,
  `http-intake.logs.us5.datadoghq.com`): out.** The hostname is shared by
  every Datadog customer in the region; the customer key rides in the
  payload, not the host. They remain `shared_generic`-excluded. This is a
  known residual leak; the alternative (proxying all Datadog RUM traffic of
  every app on the machine) is worse.
- **Generic statsig/launchdarkly/feature-gate endpoints: out.** Same
  reasoning — the API key is in the request, the host is shared.
- **Persona KYC (`withpersona.com`): out.** OpenAI demonstrably uses Persona
  for identity verification (including OpenAI-dedicated subdomains found in
  certificate-transparency logs), but the user-facing verification flow runs
  on shared Persona infrastructure, no upstream AI rule source includes it,
  and the verification is a one-time flow rather than continuous session
  traffic. Revisit if upstream rule sets start listing it.
- **`reject_set` telemetry (e.g. `copilot-telemetry.githubusercontent.com`,
  `statsig.anthropic.com`): currently excluded.** These domains also appear
  in loyalsoldier's blocklist. Note the generated config contains no reject
  rules, so today they fall through to `MATCH,DIRECT` — a known tradeoff.
  Users who block telemetry locally (their own reject rules) have no leak,
  because blocked traffic never leaves the machine at all.
- **Google-hosted Gemini endpoints need no special handling.** Hosts like
  `alkalimakersuite-pa.clients6.google.com` are service-specific subdomains
  on Google's own infrastructure; upstream rule files list them with service
  hints and `google.com` is not a shared apex in this design, so they are
  attributed and emitted correctly without curation.

## Verifying a rule set before use

In `out/coverage.json`, check per-service `domains` against
`out/lock.json`'s `excluded` list. Any domain in the exclusion list with the
`shared_generic` flag is a deliberate direct-routing decision of the kind
described above — review it against your own threat model rather than
blanket-including everything.
