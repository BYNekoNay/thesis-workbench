FROM node:24-alpine

RUN corepack enable

WORKDIR /app

COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
COPY apps/web/package.json ./apps/web/
RUN pnpm install --frozen-lockfile

COPY apps/web ./apps/web

RUN pnpm --filter @tsw/web build

EXPOSE 3000

CMD ["pnpm", "--filter", "@tsw/web", "start"]
