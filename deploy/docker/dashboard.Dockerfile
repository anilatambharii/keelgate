# syntax=docker/dockerfile:1.7
# Keelgate Cloud dashboard. PROPRIETARY (ee/LICENSE): never push this image to a public registry.
# The build context is the dashboard directory:
#   docker build -f deploy/docker/dashboard.Dockerfile -t keelgate-cloud/dashboard:dev ee/dashboard

FROM node:22-bookworm-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb AS build
ENV NEXT_TELEMETRY_DISABLED=1
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
# NEXT_PUBLIC_CONTROL_PLANE_PUBLIC_URL is deliberately unset here. A value present at build time
# would be compiled into the image; left unset, the server reads it from the environment.
RUN NEXT_OUTPUT=standalone npm run build

FROM node:22-bookworm-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb
LABEL org.opencontainers.image.title="keelgate-cloud-dashboard" \
      org.opencontainers.image.licenses="LicenseRef-Keelgate-EE"
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    HOSTNAME=0.0.0.0 \
    PORT=3000
# upgrade: security fixes Debian has released since the pinned base image was built.
# The server is started with node alone, so the package managers and their bundled dependencies
# are removed.
RUN apt-get update \
 && apt-get upgrade --yes \
 && rm -rf /var/lib/apt/lists/* \
 && rm -rf /usr/local/lib/node_modules /opt/yarn-* \
      /usr/local/bin/npm /usr/local/bin/npx /usr/local/bin/corepack \
      /usr/local/bin/yarn /usr/local/bin/yarnpkg
WORKDIR /app
COPY --from=build /app/.next/standalone ./
COPY --from=build /app/.next/static ./.next/static
USER 1000:1000
EXPOSE 3000
CMD ["node", "server.js"]
