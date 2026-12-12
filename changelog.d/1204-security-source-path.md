### Fixed

- The product report and compile manifest name a product's security policy file relative to the hub (`model/security/<product>.ttl`), not by its absolute path. Two clones of the same hub now emit identical bytes, and the report no longer reveals the local folder layout (#1204).
