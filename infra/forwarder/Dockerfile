# The forwarder: what the core and app web apps run with web_apps = "forward" (infra/main.tf).
# It passes each request on to the same environment on the AKS cluster, with the body and the
# reply streamed, or sends browsers on there (FORWARD_MODE), so the azurewebsites.net URLs
# that installed hooks, SDKs and shared links name keep working. The web app's app setting
# UPSTREAM_HOST names the host on the cluster.
#
#   docker build -t <registry>/forwarder:<tag> infra/forwarder
FROM nginx:1.30.9-alpine
# The entrypoint of the image then writes the DNS servers of the container into
# NGINX_LOCAL_RESOLVERS, which the template names, so that nginx looks the cluster's host up
# again when its IP changes.
ENV NGINX_ENTRYPOINT_LOCAL_RESOLVERS=1
# proxy (the default) passes each request on; redirect sends browsers on (default.conf.template).
ENV FORWARD_MODE=proxy
COPY default.conf.template /etc/nginx/templates/default.conf.template
COPY proxy.conf redirect.conf /etc/nginx/forward-modes/
