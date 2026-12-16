# What is real, what is simulated

| Part | Status |
|---|---|
| Queue, cache, PDF reading, OCR, PII removal, approvals, freeze, locks, audit chain, row-level security | Real code, covered by tests |
| AI extraction and scoring | **Mock.** Skills are matched by rules, with a 0.4 s simulated delay. Same interface a real model would use |
| AI cost | Real call counts x the price list below. Not an invoice |
| PeopleCore | Tables in the same database, read only through `PeopleCoreAdapter` |
| Bench ERP | **Mock transport.** It does enforce the 01:00-01:30 ICT lock, HTTP 409 on duplicates and HMAC signing |
| Sign-on | Mock: a user menu |
| People, companies, CVs | Generated. Nobody is real |

## Price list (clean data room v2.0, section 5.3)

| Step | Price |
|---|---|
| Parse, scrub, embed | $0.0005 per new CV |
| Local reranker | $0.01 per batch that has new CVs |
| Frontier LLM | $0.018 per CV, top 15 new CVs only |

Cold batch of 120 CVs: 120 x 0.0005 + 0.01 + 15 x 0.018 = **$0.34**. Filter, weight and job-description edits re-sort cached profiles: **$0**. Over 15 runs: $0.34 / 15 = **$0.023 per run**.

## Gross margin, AI fix only

Ledger figures from the clean data room, section 1.3. AI cost falls to $0.023 / $4.12 = 0.6% of today.

| | Silico | Carbon Bank |
|---|---|---|
| Contract value per year | $135,000 | $285,000 |
| AI cost per month today | $5,850 | $3,914 |
| AI cost as a share of revenue | 52.0% | 16.5% |
| Margin today | 19.4% | 56.9% |
| **Margin after** | **~71%** | **~73%** |

Section 5.3 of the data room quotes ~86% and ~87%. Removing AI cost alone does not reach those numbers from the ledger above; for Carbon Bank it needs the $3,875 per month of manual account-management work to go too. We quote the lower figures. Both clear the 65% floor. They are projections until the pilot measures them.

## Conflicts in the source documents, and what we chose

| Conflict | Choice |
|---|---|
| Design system: confirm any batch above $0.25. Data room: no cost pop-ups for Silico | Tenant setting. Carbon Bank confirms, Silico does not |
| Data room: guest page 100% Silico-branded. Design system: no white-labelling in v2.0 | Brand name and wording change; colours and components stay canonical |
