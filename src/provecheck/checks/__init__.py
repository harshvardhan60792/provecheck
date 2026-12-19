"""Checks. Each looks at a claim from one angle and returns evidence.

Claim checks have the shape   check(ctx, claim) -> list[Evidence]
Scanners have the shape       scan(ctx) -> list[Finding]
"""
