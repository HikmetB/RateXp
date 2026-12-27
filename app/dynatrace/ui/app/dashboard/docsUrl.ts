// The docs site that the header's Docs button opens: the one that the core of this copy's
// environment serves at /guide/ (docs-server/mkdocs.yml): prod's core web app, and dev's core
// on the AKS cluster (infra/ outputs core_url and aks_core_url).
import { environment } from "./loadDashboard";

const CORE_URL =
  environment === "dev"
    ? "https://ratexp-dev-core.westeurope.cloudapp.azure.com"
    : "https://ratexp-core.westeurope.cloudapp.azure.com";

export const docsUrl = `${CORE_URL}/guide/`;
