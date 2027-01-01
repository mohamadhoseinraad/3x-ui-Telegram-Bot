# Docker image workflow

- `docker-image.yml` publishes `latest` and the commit SHA on pushes to `main`. Pushing a Git tag such as `v1.5.0` builds and publishes only the matching GHCR version tag. Pull requests targeting `main` build without registry credentials or publishing.
- Review `Dockerfile`, `requirements-web.txt`, and `docker-compose.yml` together when changing runtime packaging. One Python 3.12 image supplies both the `start-web` and `start-bot` wrappers. The image defaults to the web process.
- Compose uses the published image for both processes, maps web port 5500, reads `.env`, and shares the `bot_data` volume with `DB_FILE=/data/xui_bot_.db`. Keep the persistent database path aligned across the two services.
- CI builds from a Git checkout. Local Docker builds use the working tree, and the Dockerfile copies the build context into the image. Use a clean context for build checks to keep local `.env` and SQLite files out of the image.
