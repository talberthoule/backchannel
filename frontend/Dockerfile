FROM node:24-alpine@sha256:0b019592717d952c939500c73f855a8441f7b6d0b9ad4b4cdcaf086c7de477c4 AS build
WORKDIR /app
# npm ci, not npm install, so the image resolves the committed lockfile
# exactly - the same tree CI tests and the desktop bundles ship (ALP-246).
# The lockfile is required, not optional: the old `package-lock.json*` glob
# tolerated its absence, which npm install would silently resolve around and
# npm ci cannot. Copy it unglobbed so a missing lockfile fails here, at COPY,
# instead of further down with a less obvious error.
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
RUN npm run build

FROM nginx/nginx-unprivileged:stable-alpine@sha256:4d4a6da0f8f556d28219a23cf9560936a6c340575989adb5446e56847bf74829
COPY --from=build /app/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
USER 101:101
EXPOSE 8080
