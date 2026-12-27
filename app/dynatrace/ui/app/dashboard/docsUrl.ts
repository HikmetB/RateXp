// The docs site that the header's Docs button opens: the one that the core of this copy's
// environment serves at /guide/ (docs-server/mkdocs.yml): the core of prod or dev on the AKS
// cluster (infra/ output core_url).
import { environment } from "./loadDashboard";

const CORE_URL =
  environment === "dev"
    ? "https://ratexp-dev-core.westeurope.cloudapp.azure.com"
    : "https://ratexp-core.westeurope.cloudapp.azure.com";

export const docsUrl = `${CORE_URL}/guide/`;
