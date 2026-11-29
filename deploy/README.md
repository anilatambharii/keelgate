# Deploy

| Path | Contents |
|---|---|
| `docker/` | Images for the Cloud control plane and dashboard, a local end-to-end stack, the database role bootstrap, and dev-stack init SQL |
| `helm/keelgate-cloud/` | Kubernetes chart |
| `terraform/aws/` | VPC, EKS, RDS Postgres, ECR, KMS and Secrets Manager containers |

> **Private deployments only.** The control plane's known gaps ([ADR-0006](../docs/adr/0006-control-plane-architecture.md))
> are still open: no e-mail verification or CAPTCHA, no sandbox for policy evaluation, SSO domains
> not proven, no storage quotas. Do not let anyone you do not trust reach it.
>
> **Stripe is test mode only.** The server refuses a non-test key and nothing here overrides that.
>
> **Proprietary images.** Both contain `ee/` code. Push them to private registries only.

The Terraform has been format-checked, validated and tested against a mocked provider. **It has
never been planned or applied against an AWS account.** Expect to fix things the first time, and
review the plan before applying: these resources cost money while they exist.

The open-source harness needs none of this: `pip install keelgate`.

## Try the images locally

The short way, with the one-click Demo page, is in [ee/README.md](../ee/README.md):
`uv run python deploy/docker/cloud/local.py up`. It adds `docker/compose.demo.yml`, which is for
a developer's machine only: the chart and Terraform deploy no demo runner. By hand, without the
demo:

```bash
export POSTGRES_ADMIN_PASSWORD=$(openssl rand -hex 24) KG_OWNER_PASSWORD=$(openssl rand -hex 24)
export KG_APP_PASSWORD=$(openssl rand -hex 24) KEELGATE_CP_SECRET_KEY=$(openssl rand -hex 32)
docker compose -f deploy/docker/compose.cloud.yml up -d --build --wait control-plane dashboard
bash deploy/docker/cloud/smoke.sh http://localhost:3000
docker compose -f deploy/docker/compose.cloud.yml down -v
```

Use hex passwords: they go into connection URLs unescaped. If port 8000 is taken, also set
`KEELGATE_LOCAL_API_PORT`.

## AWS

### 1. Infrastructure

```bash
cd deploy/terraform/aws
cp terraform.tfvars.example terraform.tfvars   # set cluster_admin_principal_arns
cp backend.tf.example backend.tf               # a private, versioned, encrypted state bucket
terraform init
terraform plan -out=tfplan                     # read it
terraform apply tfplan
```

The Kubernetes API is private by default, so run `kubectl` and `helm` from inside the VPC (a VPN
or a bastion, which this module does not create), or set `cluster_public_access_cidrs` to your own
address ranges.

Not created: a load balancer controller, DNS, TLS certificates, a state bucket, alarms.

### 2. Images

Build both images, push them to the repositories in the `repository_urls` output, and note the
digests. Tags are immutable.

### 3. Database roles (once)

`migrate` grants the application role its access but does not create it. From a host that can reach
the database, with the administrator password from the `database_admin_secret_arn` secret:

```bash
KG_OWNER_PASSWORD=... KG_APP_PASSWORD=... PGPASSWORD=... \
  psql "host=<database host> user=kg_admin dbname=postgres sslmode=require" \
  -f deploy/docker/cloud/bootstrap-roles.sql
```

The control plane's tenant isolation relies on `kg_app` being unprivileged. The script fails if
either role is a superuser or can bypass row-level security.

### 4. Secrets

Terraform creates empty Secrets Manager entries so that no value enters its state. Store your
values there, then create the Kubernetes secrets from them (by hand, or with an operator such as
External Secrets, which is not installed here).

| Kubernetes secret | Key | Value |
|---|---|---|
| `keelgate-cloud-app` | `database-url` | `kg_app` connection URL |
| | `secret-key` | 32 or more random characters. Changing it signs everyone out and makes stored SSO client secrets unreadable |
| | `stripe-api-key` | `sk_test_...` (only with `stripe.enabled`) |
| | `stripe-webhook-secret` | the test-mode webhook secret (only with `stripe.enabled`) |
| `keelgate-cloud-migrate` | `owner-database-url` | `kg_owner` connection URL |

To verify the database's certificate, create a ConfigMap with key `ca.pem` holding the
[RDS CA bundle](https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem), set
`database.caConfigMap`, and end both URLs with
`?sslmode=verify-full&sslrootcert=/etc/keelgate/db-ca/ca.pem`. `sslmode=require` encrypts but does
not check who answers.

### 5. Install

```yaml
# my-values.yaml
images:
  controlPlane: {repository: <ecr>/keelgate-staging/control-plane, digest: "sha256:..."}
  dashboard: {repository: <ecr>/keelgate-staging/dashboard, digest: "sha256:..."}
config:
  publicUrl: https://cp.internal.example.com
  dashboardUrl: https://app.internal.example.com
database:
  caConfigMap: rds-ca
networkPolicy:
  databaseCidrs: [...]   # the database_subnet_cidrs output
```

```bash
helm upgrade --install keelgate deploy/helm/keelgate-cloud -n keelgate --create-namespace \
  -f my-values.yaml --wait
```

The dashboard's session cookie is `Secure`, so serve it over HTTPS (or use
`kubectl port-forward` to `localhost`).

## Operating notes

- **One control-plane replica.** Rate limits and the policy-evaluation cap are in process memory.
  The chart has no replica setting. An upgrade or node failure is a short outage, during which
  agents' gated actions are refused: they fail closed.
- **Sign-in limits are shared behind the dashboard.** The dashboard does not pass the caller's
  address on, so the control plane sees the dashboard pod. Everyone signing in through one pod
  shares its limit (`config.signupPerMinute`, `config.loginPerMinute`). Apply per-client limits at
  your ingress.
- **Behind a proxy** in front of the control plane, set `config.forwardedAllowIps` to the proxy's
  addresses. `*` is refused.
- **Network policies need enforcement.** The Terraform enables it in the AWS VPC CNI. On another
  cluster, check that your network plugin enforces them, or they do nothing.
- **Outbound traffic** from the control plane is HTTPS to public addresses, DNS and the database.
  An identity provider on a private address is blocked until you narrow
  `networkPolicy.httpsExceptCidrs` deliberately.
- **Rolling back** the chart does not roll back a database migration. Take a snapshot first.
- **Deleting** the stack: the database has deletion protection and takes a final snapshot.

## Checks

`make deploy-check` runs the chart and Terraform checks (needs `helm` and `terraform`; no AWS
credentials). The *Deploy checks* workflow also builds both images and signs up through them, once
under Compose and once installed with the chart in a throwaway `kind` cluster. Under Compose it
also runs the one-click demo from start to finish.

It then scans the control plane, dashboard and demo runner images for known vulnerabilities, on every pull request and weekly. All findings
are listed in the job summary. The check fails on a high or critical finding that has a fixed
version; a finding with no fix is listed and does not fail it, so read the list before deploying.
The Dockerfiles install Debian's security updates over the pinned base image, so two builds of the
same commit can contain different package versions.
