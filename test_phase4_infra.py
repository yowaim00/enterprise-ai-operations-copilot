import tomllib
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent


class Phase4InfraTest(unittest.TestCase):
    def test_k8s_hardening_manifests_are_valid_and_aligned(self):
        api_docs = list(yaml.safe_load_all((ROOT / "deploy/k8s/api.yaml").read_text(encoding="utf-8")))
        deployment = next(d for d in api_docs if d["kind"] == "Deployment")
        api_container = next(c for c in deployment["spec"]["template"]["spec"]["containers"] if c["name"] == "api")
        self.assertIn("requests", api_container["resources"])
        self.assertIn("limits", api_container["resources"])
        self.assertEqual(deployment["spec"]["template"]["spec"]["securityContext"]["runAsUser"], 65532)
        self.assertTrue(
            any(e.get("name") == "DOCS_DB_PASSWORD" and e["valueFrom"]["secretKeyRef"]["optional"] is True
                for e in api_container["env"])
        )

        hpa = yaml.safe_load((ROOT / "deploy/k8s/hpa.yaml").read_text(encoding="utf-8"))
        self.assertEqual(hpa["apiVersion"], "autoscaling/v2")
        self.assertEqual(hpa["spec"]["scaleTargetRef"]["name"], "copilot")
        self.assertEqual(hpa["spec"]["minReplicas"], 2)
        self.assertEqual(hpa["spec"]["maxReplicas"], 8)

        pdb = yaml.safe_load((ROOT / "deploy/k8s/pdb.yaml").read_text(encoding="utf-8"))
        self.assertEqual(pdb["spec"]["selector"]["matchLabels"]["app"], "ops-api")

        netpols = list(yaml.safe_load_all((ROOT / "deploy/k8s/networkpolicy.yaml").read_text(encoding="utf-8")))
        names = {p["metadata"]["name"] for p in netpols}
        self.assertEqual(names, {"default-deny-ingress", "api-allow-ingress", "data-from-api-only"})

        ingress = yaml.safe_load((ROOT / "deploy/k8s/ingress.yaml").read_text(encoding="utf-8"))
        self.assertEqual(ingress["metadata"]["annotations"]["nginx.ingress.kubernetes.io/proxy-body-size"], "10m")

        kustomization = yaml.safe_load((ROOT / "deploy/k8s/kustomization.yaml").read_text(encoding="utf-8"))
        self.assertIn("hpa.yaml", kustomization["resources"])
        self.assertIn("networkpolicy.yaml", kustomization["resources"])

    def test_pyproject_and_ci_workflows_parse_cleanly(self):
        pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(pyproject["tool"]["ruff"]["target-version"], "py313")

        docker_wf = yaml.safe_load((ROOT / ".github/workflows/docker.yml").read_text(encoding="utf-8"))
        self.assertIn("build-and-scan", docker_wf["jobs"])
        self.assertIn("65532", str(docker_wf))
        self.assertIn("trivy", str(docker_wf).lower())

        infra_wf = yaml.safe_load((ROOT / ".github/workflows/infra.yml").read_text(encoding="utf-8"))
        self.assertEqual(set(infra_wf["jobs"].keys()), {"terraform", "kubernetes", "monitoring"})
