"""Write openapi.yaml from the running app definition (keeps the contract and the service identical)."""
import json
import os
import sys

import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("STORAGE_BACKEND", "local")
from musicengine.api import app  # noqa: E402

spec = json.loads(json.dumps(app.openapi()))
path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "openapi.yaml")
with open(path, "w") as f:
    yaml.safe_dump(spec, f, sort_keys=False, allow_unicode=True)
print(f"wrote {path} (OpenAPI {spec['openapi']}, {len(spec['paths'])} paths)")
