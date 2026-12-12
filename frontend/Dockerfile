# syntax=docker/dockerfile:1.7

# CHG-294 R2: Node's bundled crypto and Alpine's crypto are separate repair targets.
# IMG537-005: Alpine has no snapshot service and drops old -rN releases, so
# packages are not version-pinned; the digest-pinned base plus apk upgrade
# take the current fixes of the Alpine 3.24 branch.
FROM node:24.21.0-alpine3.24@sha256:be80f76cf40ec8e42b9bec49f60a55e0660f30af58d3e5a25530785b30ea67e2 AS node-alpine
RUN apk upgrade --no-cache

FROM node-alpine AS base
RUN apk add --no-cache openssl

# CHG-301 R2: repair npm's own bundled dependencies, not application locks.
ADD --checksum=sha256:dd77c48eb845f4856c2cdba347cfb52bd877a2655a1ea48ff0c4796e3df9dd7b https://registry.npmjs.org/npm/-/npm-11.21.1.tgz /tmp/npm-11.21.1.tgz
ADD --checksum=sha256:29c4b8e0b2d86cb8795571c1959012ce057a14ecfd34858335f47c31e770a04f https://registry.npmjs.org/undici/-/undici-6.29.1.tgz /tmp/undici-6.29.1.tgz
RUN npm install --global --ignore-scripts --no-audit --no-fund /tmp/npm-11.21.1.tgz \
    && node -e "if(require('/usr/local/lib/node_modules/npm/node_modules/undici/package.json').version !== '6.29.0') process.exit(1)" \
    && rm -rf /usr/local/lib/node_modules/npm/node_modules/undici \
    && mkdir /usr/local/lib/node_modules/npm/node_modules/undici \
    && tar -xzf /tmp/undici-6.29.1.tgz --strip-components=1 -C /usr/local/lib/node_modules/npm/node_modules/undici \
    && node -e "const p=require('/usr/local/lib/node_modules/npm/node_modules/undici/package.json'); if(p.name !== 'undici' || p.version !== '6.29.1' || Object.keys(p.dependencies || {}).length) process.exit(1)" \
    && rm /tmp/npm-11.21.1.tgz /tmp/undici-6.29.1.tgz \
    && npm cache clean --force

FROM base AS deps
WORKDIR /app
COPY package.json package-lock.json ./
# CHG-579 NPMPROD579-001: the build needs no test or lint packages.
RUN npm ci --omit=dev --no-audit --no-fund

FROM base AS builder
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1
ENV NEXT_OUTPUT=standalone
COPY --from=deps /app/node_modules ./node_modules
COPY . .
# IMG550-002: COPY keeps the build context's modes; a source unpacked with
# umask 077 would ship files the runtime user cannot read. Make the files the
# runner copies readable (directories 0755, existing execute bits kept).
RUN npm run build \
  && chmod -R u+rwX,go+rX,go-w .next/standalone .next/static public

# IMG537-004: the runtime starts from the upgraded node image, without the npm
# repair layers of `base`; npm and npx are removed because nothing runs them.
FROM node-alpine AS runner
WORKDIR /app
ENV NODE_ENV=production
ENV NEXT_TELEMETRY_DISABLED=1

# The standalone server reads HOSTNAME; Docker sets it to the container id.
ENV HOSTNAME=0.0.0.0
ENV PORT=3000

RUN addgroup -S -g 10001 nomosmart \
  && adduser -S -u 10001 nomosmart -G nomosmart \
  && rm -rf /usr/local/lib/node_modules/npm /usr/local/bin/npm /usr/local/bin/npx
# OPT424-042: traced standalone server only; code is root-owned and read-only,
# and only .next/cache is writable by the runtime user.
COPY --from=builder /app/.next/standalone ./
COPY --from=builder /app/.next/static ./.next/static
COPY --from=builder /app/public ./public
RUN mkdir -p .next/cache && chown nomosmart:nomosmart .next/cache

USER nomosmart
EXPOSE 3000
CMD ["node", "server.js"]
