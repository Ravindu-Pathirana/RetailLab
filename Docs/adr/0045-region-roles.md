# 0045. One fixed role per region, filtered on the store

- Status: Accepted
- Date: 2026-12-28

## Context

Brief 7.5: "A regional manager sees only their own region (tested with "View as")." There are four regions and one
manager for each. The COO and the category manager need the whole company.

## Options considered

1. **One role per region**, with the region's name in the filter.
2. **One role that looks up the user's e-mail** (`USERPRINCIPALNAME()`) in a table of users and regions. Better with many
   regions or managers who change often. It needs that table, somebody to keep it, and real accounts to test with.
3. **One report per region.** Four copies to change each time.

## Decision

Option 1. The roles `North`, `South`, `East` and `West` each have one filter: `Store[Region]`. It flows from Store to
Sales and Returns, so every measure and visual follows it without a change. A query with `ALL(Store)` cannot lift it.

**A role `All regions`** has no filter. In the Power BI Service a viewer without a role sees nothing, so the COO and
the category manager need one.

**What is not filtered, on purpose:**
- Health tables (pages 7 and 9): files, runs and rejected rows are about the whole company's load, not about sales.
- The Customer and Product lists: they have no amounts and no names, e-mails or phones of customers. 2,480 of the 2,517
  customers with a purchase shop in all four regions.
- The calendar's hidden marks, such as the first day with sales: worked out at refresh for the whole company, so every
  region is compared over the same days ([ADR 0041](0041-power-bi-model-as-text.md)).

## Consequences

- A new region needs a new role. Until then only `All regions` sees its stores: nothing leaks. A unit test compares the
  roles with the regions that silver accepts.
- A store that moves to another region moves with its whole history: a store has no versions
  ([ADR 0020](0020-store-dimension-scd1.md)).
- The Denver page is empty for North, South and East: the store is in West.
- The roles protect the published report, for people with the Viewer role in the workspace. Somebody who can edit the
  workspace, or who has the project files and access to SQL Server, sees everything.
- Who has which role is set in the Power BI Service, not in Git.
- Tests: on the real data the query behind every visual runs as each of the four roles. No other region or store
  appears, the figures equal SQL, and the four regions add up to the company.
