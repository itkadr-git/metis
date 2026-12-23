## REMOVED Requirements

### Requirement: The provider account store stays out of routing

**Reason**: This increment activates one serving consumer: the
`grok_subscription` model-source serving path acquires and settles serving
leases through the pool. The blanket "no routing path consults the pool" rule
no longer describes the system, so it is re-added below scoped to ChatGPT
routing with the Grok exception stated.

**Migration**: None. ChatGPT account selection and every other route keep
never touching the store or the pool; only the Grok source path consults the
pool.

## ADDED Requirements

### Requirement: The provider account store stays out of ChatGPT routing

The provider account store and the serving pool SHALL NOT be read or written
by ChatGPT request routing or account selection, with one activated exception:
the `grok_subscription` model-source serving path SHALL acquire and settle
leases through the pool under the Grok routing capability's health rules. No
other route, dashboard surface, or LoadBalancer path SHALL consult the pool;
activating it for another provider SHALL be a separate provider integration
change.

#### Scenario: Store mutations leave ChatGPT routing untouched

- **GIVEN** the running proxy with its existing account pool
- **WHEN** provider account records are upserted, replaced, or deleted
- **THEN** no ChatGPT routing or selection code path consults the store, and
  the selection behavior is unchanged

#### Scenario: The serving pool serves the Grok source path only

- **GIVEN** the running proxy with an enabled `grok_subscription` source
- **WHEN** requests are routed and accounts are selected
- **THEN** only the Grok model-source serving path consults the serving pool,
  and the ChatGPT LoadBalancer behavior is unchanged
