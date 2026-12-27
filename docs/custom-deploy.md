# Custom deploy: run your own RateXp

- [Deploy to Azure](#deploy-to-azure-from-zero-to-live)
  - [Before you start](#before-you-start-the-tools-you-need)
  - [Steps](#steps-deploy-ratexp-to-azure)
  - [Optional extras](#optional-extras-set-in-terraformtfvars)
  - [Terraform and config.yaml](#terraform-and-configyaml-which-one-counts)
  - [Kubernetes](#kubernetes-run-an-environment-on-aks)
  - [Dev environment](#dev-environment-test-a-change-before-prod)
  - [Destinations](#destinations-where-core-writes-the-feedback)

You can run your own copy of RateXp in place of the hosted service. This page has one section
for each cloud (now: Azure).

## Deploy to Azure: from zero to live

One Terraform stack creates all of RateXp on Azure:

- **Web apps:** two web apps, `core` and `app`.
- **Retention Function:** the `retention` Function deletes old ratings one time each hour.
- **Database:** a managed PostgreSQL server.
- **Registry:** a container registry for the images.

The `core` and `app` web apps sign in to the database through Microsoft Entra ID. Thus, you do
not keep a database password anywhere.

### Before you start: the tools you need

1. Install the Azure CLI.
2. Run `az login`.
3. Install Terraform.
4. Install Docker.
5. Install `psql`, the PostgreSQL client. Step 3 uses `psql`.

### Steps: deploy RateXp to Azure

1. **Create the Azure resources.** In `infra/`, copy `terraform.tfvars.example` to
   `terraform.tfvars`:

   ```bash
   cd infra
   cp terraform.tfvars.example terraform.tfvars
   ```

   Write your `subscription_id` in `terraform.tfvars`. Then run Terraform:

   ```bash
   terraform init && terraform apply
   ```

2. **Build the images. Then push the images to the registry.** Run these commands in `infra/`:

   ```bash
   az acr login --name "$(terraform output -raw acr_name)"
   docker build -t "$(terraform output -raw core_image)" --build-context repo=.. ../core && docker push "$(terraform output -raw core_image)"
   docker build -t "$(terraform output -raw app_image)" -f ../app/ratexp/Dockerfile --build-context core=../core ../app/ratexp && docker push "$(terraform output -raw app_image)"
   docker build -t "$(terraform output -raw retention_image)" -f ../core/Dockerfile.retention ../core && docker push "$(terraform output -raw retention_image)"
   ```

3. **Give the `core` and `app` web apps and the `retention` Function access to the database.**
   Run [`infra/grant-db-access.sql`](../infra/grant-db-access.sql) one time, as the header of
   the file tells. Connect as the Entra admin of the server (by default, the account that ran
   `terraform apply`):

   1. In the Azure portal, add your IP address under **Networking** of the PostgreSQL server.
      Or, in place of the IP address, run step 3 in Azure Cloud Shell.
   2. Get a database token:

      ```bash
      export PGPASSWORD="$(az account get-access-token --resource-type oss-rdbms --query accessToken -o tsv)"
      ```

   3. Connect with `psql`. For `user`, use `entra_admin_principal_name` (default
      `ratexp-deployer`). For `dbname`, use the database that the header names for each part:

      ```bash
      psql "host=$(terraform output -raw postgres_fqdn) user=ratexp-deployer dbname=postgres sslmode=require"
      ```

   - **Retention grant:** The last statement of Part B gives the `retention` Function access to
     the tables `feedback` and `transcript`. The `core` web app makes the tables at its first
     rating. Thus, run the last statement of Part B again after the first rating.

4. **Stop each web app and the `retention` Function. Then start each web app and the
   `retention` Function again.** Azure then pulls the images that you pushed. Do not use `az webapp restart`, because
   `az webapp restart` continues to use the old cached image.

   ```bash
   for name in "$(terraform output -raw core_name)" "$(terraform output -raw app_name)"; do
     az webapp stop --resource-group "$(terraform output -raw resource_group)" --name "$name"
     az webapp start --resource-group "$(terraform output -raw resource_group)" --name "$name"
   done
   az functionapp stop --resource-group "$(terraform output -raw resource_group)" --name "$(terraform output -raw retention_name)"
   az functionapp start --resource-group "$(terraform output -raw resource_group)" --name "$(terraform output -raw retention_name)"
   ```

5. **Send the ratings to your own core.** Install the RateXp plugin as
   [Quick start](../README.md#quick-start) tells. The plugin sends to the hosted
   core. To send to your own core, add this line to your shell profile, such as `~/.bashrc` or
   `~/.zshrc`. Then start the coding agent again:

   ```bash
   export RATEXP_URL=<the URL of your core>
   ```

   - **The URL of your core:** `terraform output -raw core_url` shows the URL.

### Optional extras: set in terraform.tfvars

[`infra/variables.tf`](../infra/variables.tf) describes each optional value:

| Values | What the values set |
|---|---|
| `enable_*` | Switch on an optional Azure part: `enable_seeder` (the seeder), `enable_labeling` (the AI model of labeling and the SDK replies) and `enable_redaction` (the AI Language account of the `azure` redaction adapter). Each part is off by default. |
| `phoenix_*` | The endpoint, the API key and the project of the `phoenix` destination of core. |
| `bluebox_*` | The OTLP endpoint and the token of the `bluebox` destination of core. |
| `dynatrace_*` | The tenant URL and the token of the `app_be_dynatrace` destination of core, and the apps host that the app reads when the Dynatrace read source is on. |
| `aks_*` | The AKS cluster that the environment also runs on: `aks_cluster_name` and `aks_resource_group`. See [Kubernetes](#kubernetes-run-an-environment-on-aks). |
| `web_apps` | What the web apps run: `"app"` (core, the app and the Functions, the default), `"forward"` (only forward each request to the cluster, see [Kubernetes](#kubernetes-run-an-environment-on-aks)) or `"none"`. |

After you change a value:

- **Each value:** Run `terraform apply` again.
- **`enable_seeder`:** Also do these steps:
  1. Build `seeder_image` from `../seeder`.
  2. Push `seeder_image`, as in step 2.
  3. Stop the seeder (`seeder_name`) with `az functionapp stop`. Then start the seeder with
     `az functionapp start`.

### Terraform and config.yaml: which one counts

- **Terraform:** Terraform creates the Azure parts, and gives core and the app their endpoints
  and tokens.
- **config.yaml:** A `config.yaml` switches each part on and selects the adapter.
- **Both:** Thus, set Terraform and `config.yaml`. If both set the same value, the Terraform
  value wins (now only the redaction provider).

Each part:

| Part | `terraform.tfvars` | `config.yaml` |
|---|---|---|
| Redaction | `redaction_provider` selects the provider. `redaction_provider` wins over `redaction.provider` in `core/config.yaml`. | `redaction.enabled` in `core/config.yaml` switches redaction on or off. For the `azure` provider, put the output of `terraform output -raw language_endpoint` in `redaction.azure_endpoint` in `core/config.yaml`. |
| Labeling and SDK replies | `enable_labeling` gives core the endpoint of the AI model. | `labeling.enabled` in `core/config.yaml` switches labeling on. `sdk.enabled` switches on the SDK replies. `model.deployment` in `core/config.yaml` must be the same as `labeling_model`. |
| Destinations (Dynatrace, Phoenix, Bluebox) | The `dynatrace_*`, `phoenix_*` and `bluebox_*` values give each destination its endpoint and its token. | `write_adapters.<name>.enabled` in `core/config.yaml` switches each destination on. |
| Retention | | `retention.keep_newest` in `core/config.yaml` sets how many of the newest ratings stay. `app_be_psql`, `custom_psql` and `phoenix` each have a `retention` switch in `core/config.yaml`. |
| Read source of the app | `dynatrace_query_url` and the Dynatrace token give only the credentials of the read source. | `read_adapters` in `app/ratexp/config.yaml` selects the one read source. |

- **Destinations, No values:** If a destination is on but has no values, core skips the
  destination and writes a log entry.
- **Destinations, Write adapters:** For the list of write adapters, see
  [Destinations](#destinations-where-core-writes-the-feedback).
- **Retention, Deletion:** The `retention` Function deletes the older ratings and conversations
  permanently, one time each hour. The image of the `retention` Function contains the same
  `core/config.yaml`.
- **Retention, Dynatrace and Bluebox:** core never deletes from Dynatrace or Bluebox.
- **After a change in `terraform.tfvars`:** Run `terraform apply` again.
- **After a change in a `config.yaml`:** The image contains the `config.yaml` file. Build and
  push the image again (step 2). Then stop and start the web app (step 4).

### Kubernetes: run an environment on AKS

The environments can also run on one AKS cluster, each environment in a namespace of its own
(`ratexp-dev`, `ratexp-prod`). On the cluster, core and the app run as Deployments, and the
retention and the seeder run as CronJobs. Dev and prod run on the cluster.

- **Terraform:** [`infra/cluster/`](../infra/cluster/) creates the cluster `aks-ratexp` in the
  resource group of prod (`rg-ratexp`), and lets its nodes pull the images from the registry
  of prod (`ratexpacr`). When `aks_cluster_name` names the cluster, the stack in `infra/` gives
  the pods of the environment their identities and their access.
- **Kubernetes objects:** [`k8s/cluster/`](../k8s/cluster/) holds what the environments share:
  the Let's Encrypt issuer and one public IP for each host. [`k8s/base/`](../k8s/base/) holds
  core, the app and the retention, and [`k8s/components/seeder/`](../k8s/components/seeder/)
  holds the seeder. The overlay of each environment in [`k8s/overlays/`](../k8s/overlays/)
  sets the namespace, the hosts, the image tags and the seeder schedule.
- **URLs:** Each host is the Azure DNS name of its public IP, after the name of the web app:
  `https://ratexp-dev-core.westeurope.cloudapp.azure.com`. Let's Encrypt gives each host its
  certificate.
- **Sign-in:** Each pod signs in to PostgreSQL and Azure OpenAI as an identity of its own
  (`ratexp-dev-aks-core`), with the token of its Kubernetes service account. Thus, no pod keeps
  a password or a key.
- **Image tags:** The overlay names each image by the commit that the image is built from.
- **Retention:** The retention CronJob runs the image of core.
- **Old URLs:** With `web_apps = "forward"`, the core and app web apps of the environment run
  only the forwarder of [`infra/forwarder/`](../infra/forwarder/). The core web app passes
  each request on to the cluster, so its `azurewebsites.net` URL keeps working for the
  installed hooks and SDKs, and core keeps handing out that URL. The app web app sends each
  browser on to the dashboard on the cluster: through a proxy, the live updates of one open
  dashboard would send about 300 MB a day. With `plan_sku = "F1"`, the
  forwarders cost nothing, but each web app can send only 165 MB a day. Over that, Azure
  answers 403 until 00:00 UTC. The CronJob of
  [`k8s/components/forwarder-ping/`](../k8s/components/forwarder-ping/) calls each forwarder
  every 10 minutes, so that the Free plan does not put it to sleep. Prod's web apps forward.

#### Create the cluster: one time

1. **Create the cluster.** The default (prod) environment of `infra/` must exist first: the
   cluster goes into its resource group and pulls from its registry. Run this command in
   `infra/cluster/`:

   ```bash
   terraform init && terraform apply -var subscription_id="$(az account show --query id -o tsv)"
   ```

2. **Get the credentials of the cluster.** Put them in a file of their own, so that the
   other contexts of `kubectl` stay as they are:

   ```bash
   az aks get-credentials --resource-group rg-ratexp --name aks-ratexp --file ~/.kube/ratexp-aks
   export KUBECONFIG=~/.kube/ratexp-aks
   ```

3. **Install the ingress.** Traefik sends each host to its namespace. cert-manager gets the
   certificates. The public IPs of step 4 lead to Traefik, so the Service of Traefik stays
   inside the cluster:

   ```bash
   helm upgrade --install traefik oci://ghcr.io/traefik/helm/traefik --version 43.2.0 --namespace traefik --create-namespace --set service.spec.type=ClusterIP
   helm upgrade --install cert-manager oci://quay.io/jetstack/charts/cert-manager --version v1.21.3 --namespace cert-manager --create-namespace --set crds.enabled=true
   ```

   - **Forwarders:** Traefik replaces the caller's IP with the forwarder's IP, so that all the
     callers of a forwarder share one rate limit of core. When an environment forwards, let
     Traefik trust the IPs of the forwarders (`terraform output -raw forwarder_outbound_ips` of
     that environment). Then core sees each caller's IP:

     ```bash
     IPS=$(terraform -chdir=infra output -raw forwarder_outbound_ips)
     helm upgrade traefik oci://ghcr.io/traefik/helm/traefik --version 43.2.0 --namespace traefik --set service.spec.type=ClusterIP --set "ports.web.forwardedHeaders.trustedIPs={$IPS}" --set "ports.websecure.forwardedHeaders.trustedIPs={$IPS}"
     ```

4. **Create the issuer and the public IPs.** Run this command in the repo root:

   ```bash
   kubectl apply -k k8s/cluster
   ```

   - **Each new environment:** Add a Service for each of its two hosts to
     `k8s/cluster/public-ips.yaml`. Then run the command again.

#### Put an environment on the cluster

Run the commands in `infra/`, with the workspace of the environment selected (`TF_WORKSPACE`).

1. **Name the cluster.** Set `aks_cluster_name = "aks-ratexp"` and
   `aks_resource_group = "rg-ratexp"` for the environment. Then run `terraform apply`.
2. **Write the two env files of the overlay.** Git ignores both files. Use the overlay of the
   environment:

   ```bash
   terraform output -raw k8s_infra_env > ../k8s/overlays/dev/infra.env
   terraform output -raw k8s_secrets_env > ../k8s/overlays/dev/secrets.env
   ```

3. **Give the pods access to the database.** Run
   [`infra/grant-db-access.sql`](../infra/grant-db-access.sql) as step 3 of Deploy to Azure
   tells. Use the names and object IDs of `terraform output aks_identity_object_ids` (the
   `-aks-core`, `-aks-app` and `-aks-retention` identities). The database lets in only Azure
   addresses. Thus, run `psql` in Azure Cloud Shell or in a pod of the cluster.
   - **Tables of a web app:** When the core web app of the environment made the tables, the
     tables belong to its role. While the web app still runs core, also run
     `GRANT "<core web app name>" TO "<-aks-core name>";`. When the web app stops running
     core, run `REASSIGN OWNED BY "<core web app name>" TO "<-aks-core name>";` in the
     database of the environment. Without these steps, a later migration of core fails.
4. **Build the images, tag them with the commit, and push them.** Build each image as step 2
   of Deploy to Azure tells, with the short commit hash as the tag
   (`git rev-parse --short HEAD`). Then write each tag as `newTag` in the `kustomization.yaml`
   of the overlay.
5. **Start the pods.** Run this command in the repo root:

   ```bash
   kubectl apply -k k8s/overlays/dev
   ```

6. **Forward the web apps (optional).** When the web apps of the environment ran RateXp, set
   `web_apps = "forward"` and run `terraform apply`. The web apps then run the forwarder, and
   their Functions go: the CronJobs of the cluster run the seeder and the retention. Write
   the env files of step 2 again, because `infra.env` now also holds `forwarder_urls`, and
   add `../../components/forwarder-ping` to the `components` of the overlay. Then set
   `plan_sku = "F1"` and run `terraform apply` again. The Free plan has no Always On: first
   turn it off on both web apps (`az webapp config set --always-on false`).

### Dev environment: test a change before prod

You can run RateXp in two Azure environments: prod and dev. Each change goes to dev first.
After the check on dev, the same images go to prod.

- **Where dev runs:** Dev runs on the AKS cluster, in the namespace `ratexp-dev`, at
  <https://ratexp-dev-app.westeurope.cloudapp.azure.com>. See
  [Kubernetes](#kubernetes-run-an-environment-on-aks).
- **Names:** Dev has no resource group of its own. Its few Azure parts are in the group of prod
  (`rg-ratexp`), with `dev` in their names: the identities of its pods (`ratexp-dev-aks-core`).
- **Web apps:** Dev has none (`web_apps = "none"`).
- **Shared with prod:** Dev uses the registry, the Azure OpenAI account, the Language account
  and the PostgreSQL server of prod. Dev runs its own image tags, and has a database of its
  own on the PostgreSQL server of prod.
- **Terraform:** Dev is the `dev` workspace of the Terraform stack in `infra/`. Prod is the
  `default` workspace.
- **Dynatrace and Bluebox:** Dev core writes to the same Dynatrace tenant and Bluebox
  workspace as prod. For how the Dynatrace views keep the dev records apart, see
  [View options](./read-the-feedback.md#view-options-where-to-see-the-human-evals).
- **`infra/dev.tfvars`:** Holds only the values that are different on dev. Git ignores
  `dev.tfvars`. Terraform also reads the `terraform.tfvars` of prod, and a value in
  `dev.tfvars` wins. Thus, keep `terraform.tfvars`. Set these values in `dev.tfvars`:

  | Value | What to set on dev |
  |---|---|
  | `environment` | `"dev"`. |
  | `phoenix_project_name` | A Phoenix project of its own. |
  | `shared_language_account_name` and `shared_language_resource_group` | The Language account of prod. Azure gives one free F0 Language account to each subscription. |
  | `shared_postgres_server_name` and `shared_postgres_resource_group` | The PostgreSQL server of prod. |
  | `pg_database` | The name of the dev database on that server, for example `"ratexp_dev"`. |
  | `aks_cluster_name` and `aks_resource_group` | The AKS cluster: `"aks-ratexp"` and `"rg-ratexp"`. |
  | `shared_resource_group`, `shared_acr_name` and `shared_openai_account_name` | The group, the registry and the Azure OpenAI account of prod: `"rg-ratexp"`, `"ratexpacr"` and `"ratexp-aoai"`. |
  | `web_apps` | `"none"`. |

#### Create dev: from zero to live

1. **Create the dev workspace one time.** `terraform workspace new` also selects the new
   workspace. Thus, select `default` again. Run these commands in `infra/`:

   ```bash
   terraform workspace new dev
   terraform workspace select default
   ```

2. **Select dev for the shell.** Then each `terraform` command in the shell uses dev, and
   each `terraform output` gives a dev name:

   ```bash
   export TF_WORKSPACE=dev
   ```

3. **Create the Azure resources of dev.** Do not copy `terraform.tfvars.example`, because the
   copy replaces the values of prod. Run this command in `infra/`:

   ```bash
   terraform init && terraform apply -var-file=dev.tfvars
   ```

4. **Put dev on the cluster.** Do the steps of
   [Put an environment on the cluster](#put-an-environment-on-the-cluster). Also build and
   push the seeder image, as [Optional extras](#optional-extras-set-in-terraformtfvars) tells.
   - **Step 3 on dev:** Run Part B connected to the dev database (`pg_database`). In Part B,
     also write the dev database in place of the database name `ratexp`.
5. **Publish the dev Dynatrace dashboard.** Run this command in `core/`:

   ```bash
   uv run python -m modules.dashboard.publish_to_dynatrace dev
   ```

6. **Install the dev copy of the RateXp Dynatrace app.** Run this command in
   `app/dynatrace/`:

   ```bash
   npm run deploy:dev
   ```

#### Deploy a change: dev first, then prod

1. **Select dev for the shell.** Run this command:

   ```bash
   export TF_WORKSPACE=dev
   ```

2. **Deploy each changed image to dev.** Do steps 4 and 5 of
   [Put an environment on the cluster](#put-an-environment-on-the-cluster) for each changed
   image.
3. **Deploy a Dynatrace change to dev.** For a change to `dashboard_for_dynatrace.yaml`, do
   step 5 of "Create dev". For a change to `app/dynatrace/`, do step 6 of "Create dev".
4. **Check the change on dev.** Open the RateXp app of dev at
   <https://ratexp-dev-app.westeurope.cloudapp.azure.com>. For a change to the plugins (`plugins/`), also
   run the agent test on dev. The **Dev**
   item of [Tests](../CONTRIBUTING.md#tests-per-component-and-whole-app) tells how.
5. **Copy the tested images to prod.** Name each changed image (`core`, `app`, `seeder`). The
   copy script writes the tag of each image in the dev overlay into the prod overlay, with no
   new build. Then the copy script applies the prod overlay and waits for core and the app.
   The retention CronJob runs the image of core. Run this command in the repo root:

   ```bash
   infra/copy-dev-images-to-prod.sh core app
   ```

6. **Publish a Dynatrace dashboard change to prod.** Run this command in `core/`:

   ```bash
   uv run python -m modules.dashboard.publish_to_dynatrace
   ```

7. **Deploy a RateXp Dynatrace app change to prod.** Run this command in `app/dynatrace/`:

   ```bash
   npm run deploy
   ```

8. **Apply a Terraform change to dev, then to prod.** On dev, always add `dev.tfvars`.
   Without `dev.tfvars`, Terraform replaces the dev resources with the names of prod. Run this
   command in `infra/`, with `TF_WORKSPACE=dev` exported:

   ```bash
   terraform apply -var-file=dev.tfvars
   ```

   Then apply the change to prod. `TF_WORKSPACE=default` selects prod, also when the shell
   exports dev:

   ```bash
   TF_WORKSPACE=default terraform apply
   ```

9. **Publish a plugin change.** Users install both plugins from `main` of
   `HikmetB1/RateXp` on GitHub: the marketplace files are in `.claude-plugin/` and
   `.cursor-plugin/` at the repo root. Push `main` after prod has the new core:

   ```bash
   git push origin main
   ```

<!-- shared ../README.md destinations -->
### Destinations: where core writes the feedback

See [Destinations](../README.md#destinations-where-core-writes-the-feedback) in the README.
<!-- /shared -->
