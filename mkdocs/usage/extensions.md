<div class="lupaxa-page-card" markdown>

# Extensions

Subclass `Policy` and override `admit`, `reserve`, `finish`, and `release`. `admit` returns a `Decision`. User code must not run while the store lock is held. Pyscope calls these methods under that lock, so keep them to counter updates.

```python
from lupaxa.pyscope.model import Decision
from lupaxa.pyscope.policies import Policy

class MaintenancePolicy(Policy):
    category = "condition"

    def admit(self, ctx, store):
        if ctx.metadata.get("maintenance"):
            return Decision("reject", "maintenance", "Maintenance active", category=self.category)
        return Decision("allow", "maintenance", category=self.category)
```

Hooks register with `on(event, handler)`. A hook that raises is isolated unless `configure(hook_errors="raise")`.

Configuration files are JSON, TOML, or a small YAML subset of mappings and scalars. Anchors and `!python` tags are rejected. Unknown keys warn, or raise when `strict` is `error`.

Manifests list declarations and versions. Importing a manifest does not execute embedded code, because the manifest has no code to execute.

</div>
