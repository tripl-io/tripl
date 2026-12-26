"""The demo warehouse: one deterministic model, served from PostgreSQL or memory.

The plan is authored; observations are scanned. The seeder authors a demo's
tracking plan from :mod:`.roster`; everything observed (metrics, anomalies,
drift, regressions, shadow events) comes from tripl's own pipeline reading this
warehouse. Every demo reads the same warehouse: the model runs on the global
UTC clock (:mod:`.calendar`), never on a demo's id or creation time.
"""
