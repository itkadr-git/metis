# Exclude matched autologin problems from routable accounts

The dashboard can report 213 routable accounts alongside 68 autologin problems without showing their intersection. Production mapping shows 54 of those problems belong to currently routable rows, so the healthy total is 159, not 213.

Preserve the existing autologin attention total and its components, but exclude only unambiguously matched attention/error records from `routableAccounts`. Ambiguous or unmatched records must not reduce routing capacity, and scheduler behavior must stay unchanged.
