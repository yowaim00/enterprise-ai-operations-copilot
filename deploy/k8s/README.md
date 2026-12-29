# Local Kubernetes deployment

Use Docker Desktop in Linux container mode and install kind, kubectl, and Terraform. Run these commands from the repository folder in PowerShell. The local demo image and generated `.env.demo` come from the [first run instructions](../../README.md).

## Create the cluster and plan its configuration

```powershell
New-Item -ItemType Directory -Path .\.local-tools -Force | Out-Null
$kube = Join-Path (Get-Location).Path '.local-tools\kubeconfig'
kind create cluster --name ops-copilot --kubeconfig $kube --wait 120s
$env:TF_VAR_kubeconfig = $kube
terraform '-chdir=deploy/terraform' init
terraform '-chdir=deploy/terraform' validate
terraform '-chdir=deploy/terraform' plan '-out=local.tfplan'
terraform '-chdir=deploy/terraform' apply local.tfplan
```

The plan targets the `kind-ops-copilot` context. It creates a namespace and a ConfigMap.

## Deploy the app

```powershell
docker image save --platform linux/amd64 --output .\.local-tools\ops-copilot-amd64.tar ops-copilot:1.0.0
kind load image-archive .\.local-tools\ops-copilot-amd64.tar --name ops-copilot
$kc = @('--kubeconfig', $kube, '--context', 'kind-ops-copilot', '-n', 'ops-copilot')
kubectl @kc create secret generic ops-copilot-secrets --from-env-file=.env.demo --dry-run=client -o yaml |
    kubectl @kc apply --server-side -f -
kubectl @kc apply -f deploy/k8s/data.yaml
kubectl @kc rollout status deployment/db --timeout=120s
kubectl @kc rollout status deployment/cache --timeout=120s
kubectl @kc apply -f deploy/k8s/api.yaml
kubectl @kc rollout status deployment/copilot --timeout=120s
kubectl @kc port-forward service/copilot 8003:8000 --address 127.0.0.1
```

Keep the port forward running and open [the local API docs](http://127.0.0.1:8003/docs). In a second project terminal, run:

```powershell
.\.venv\Scripts\python.exe .\evaluate.py --url http://127.0.0.1:8003
```

The database uses a local persistent volume and the API has readiness and liveness probes. This deployment serves the local demo with its synthetic data and predictable routing configuration.

## Optional production hardening manifests

Additional manifests live in `deploy/k8s/` and are grouped in `kustomization.yaml`:

- `hpa.yaml`: `HorizontalPodAutoscaler` (`autoscaling/v2`), 2–8 replicas targeting 70% CPU / 80% memory (requires `metrics-server` and the resource requests in `api.yaml`).
- `pdb.yaml`: `PodDisruptionBudget` keeping at least 1 API pod available during disruptions.
- `networkpolicy.yaml`: default-deny ingress in `ops-copilot`, allowing API port `8000` from `ingress-nginx` and `monitoring`, and DB (`5432`) / Redis (`6379`) only from `app: ops-api` pods.
- `ingress.yaml`: NGINX Ingress (`ops-copilot.local`) with `10m` upload limit (matching `MAX_UPLOAD_BYTES`) and per-IP rate limiting.

Apply the full bundle with `kubectl apply -k deploy/k8s/` once an ingress controller, `metrics-server`, and a NetworkPolicy-capable CNI are installed.

The image archive command targets the tested Windows x64 machine. Substitute the kind node's platform on another machine.
