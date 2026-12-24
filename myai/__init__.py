"""MyAI product boundary.

The public product is MyAI.  Existing ``odysseus`` module, process, header,
and storage identifiers remain compatibility details for the MyDL sidecar and
the upstream application while the product surface is migrated incrementally.
"""

from myai.product_profile import ProductProfileError, load_product_profile

__all__ = ["ProductProfileError", "load_product_profile"]
