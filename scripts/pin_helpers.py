"""Reads rendered manifests on stdin and pins the unpinned busybox helper image.

The chart uses plain "busybox", which means ":latest" and a pull on every start.
"""
import sys

import yaml

docs = [d for d in yaml.safe_load_all(sys.stdin) if d]
for doc in docs:
    if doc["kind"] != "Deployment":
        continue
    for container in doc["spec"]["template"]["spec"].get("initContainers") or []:
        if container["image"] in ("busybox", "busybox:latest"):
            container.update(image="busybox:1.37", imagePullPolicy="IfNotPresent")
yaml.safe_dump_all(docs, sys.stdout, sort_keys=False)
