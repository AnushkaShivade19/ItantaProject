# Dashboard for local Docker use (docker compose up). Production uses Vercel.
FROM node:20-slim

WORKDIR /app

# Install exactly what yarn.lock pins
COPY package.json yarn.lock ./
RUN corepack enable && yarn install --frozen-lockfile

COPY . .

EXPOSE 3000
CMD ["yarn", "start"]
