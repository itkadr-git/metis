# Clarify autologin pool health counts

The queue categories explain browser-attempt state, but they do not directly show how many pool accounts require reauthentication or how many automatic attempts were deliberately stopped at an unavailable email-code step.

Add a compact pool-health summary beside the existing queue counters. Show pool `reauth_required`, halted email-code attempts and all halted attempts as separate counts without changing queue partitioning, scheduling or account state.
