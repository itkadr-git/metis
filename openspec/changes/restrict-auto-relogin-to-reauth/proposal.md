# Restrict automatic relogin to reauthentication

The scheduler currently appends every credential-complete primary onboarding record after its retry cooldown. This starts browsers for accounts that are already active in the pool and creates avoidable email-verification waits.

Restrict automatic scheduling to records mapped to `reauth_required` Metis accounts. Preserve explicit operator-started onboarding and all existing claim, retry, failure and single-active gates.
