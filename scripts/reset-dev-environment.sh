#!/bin/bash
# OntoKit Development Environment Reset Script
# This script completely resets the development environment to a clean state
# WARNING: This will delete all data including databases, users, and projects!

set -eo pipefail

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
API_DIR="${SCRIPT_DIR}/.."

echo -e "${RED}========================================${NC}"
echo -e "${RED}  OntoKit Development Environment Reset${NC}"
echo -e "${RED}========================================${NC}"
echo
echo -e "${YELLOW}WARNING: This will delete ALL data including:${NC}"
echo -e "  - PostgreSQL databases (ontokit and zitadel)"
echo -e "  - Redis cache"
echo -e "  - MinIO object storage"
echo -e "  - Zitadel users and applications"
echo -e "  - Git repositories"
echo

cd "$API_DIR"

# Compose names the volumes after the checkout's folder, so two clones in folders of
# the same name share them, and a reset in one would delete the other's data. Docker
# records on each container, but not on a volume, which folder it was started from.
PROJECT_NAME="$(docker compose config | sed -n 's/^name: *//p' | tr -d '"')"
if [[ -z "$PROJECT_NAME" ]]; then
    echo -e "${RED}Could not read this checkout's Compose project name. Nothing was deleted.${NC}"
    exit 1
fi
OWNERS="$(docker ps --all --filter "label=com.docker.compose.project=${PROJECT_NAME}" \
    --format '{{.Label "com.docker.compose.project.working_dir"}}' | sort -u)"
VOLUMES="$(docker volume ls --quiet --filter "label=com.docker.compose.project=${PROJECT_NAME}")"

while IFS= read -r owner; do
    if [[ -n "$owner" ]] && ! [[ "$owner" -ef "$PWD" ]]; then
        echo -e "${RED}The Docker project '${PROJECT_NAME}' belongs to another checkout: ${owner}${NC}"
        echo "Nothing was deleted. To give this checkout its own volumes, set"
        echo "COMPOSE_PROJECT_NAME in its .env file, or rename its folder."
        exit 1
    fi
done <<< "$OWNERS"

if [[ -n "$VOLUMES" ]]; then
    echo "Docker volumes to delete:"
    echo "$VOLUMES" | sed 's/^/  - /'
    echo
    if [[ -z "$OWNERS" ]]; then
        echo -e "${YELLOW}No container shows which checkout these volumes belong to.${NC}"
        echo "A clone in another folder named like this one would use the same volumes."
        echo
        if [[ "$1" == "--yes" ]] || [[ "$1" == "-y" ]]; then
            echo -e "${RED}Nothing was deleted. Run the script again without $1 to confirm.${NC}"
            exit 1
        fi
    fi
fi

# Confirm unless --yes flag is passed
if [[ "$1" != "--yes" ]] && [[ "$1" != "-y" ]]; then
    read -p "Are you sure you want to continue? (y/N) " -n 1 -r
    echo
    if [[ ! $REPLY =~ ^[Yy]$ ]]; then
        echo -e "${YELLOW}Aborted.${NC}"
        exit 0
    fi
fi

echo
echo -e "${BLUE}Step 1: Stopping containers and removing their volumes...${NC}"
# Compose removes only the volumes of the project checked above.
docker compose down --volumes

echo
echo -e "${BLUE}Step 2: Cleaning local git repos directory...${NC}"
if [ -d "./data/repos" ]; then
    rm -rf ./data/repos
    echo "  Removed ./data/repos"
fi

echo
echo -e "${BLUE}Step 3: Starting fresh containers...${NC}"
docker compose up -d

echo
echo -e "${BLUE}Step 4: Waiting for services to be healthy...${NC}"
# Wait for postgres
echo -n "  Waiting for PostgreSQL..."
until docker compose exec -T postgres pg_isready -U postgres > /dev/null 2>&1; do
    echo -n "."
    sleep 2
done
echo -e " ${GREEN}ready${NC}"

# Wait for Zitadel
echo -n "  Waiting for Zitadel..."
until curl -s "http://localhost:8080/debug/healthz" > /dev/null 2>&1; do
    echo -n "."
    sleep 2
done
echo -e " ${GREEN}ready${NC}"

# Wait for Zitadel login
echo -n "  Waiting for Zitadel Login UI..."
until curl -s "http://localhost:8081/ui/v2/login" > /dev/null 2>&1; do
    echo -n "."
    sleep 2
done
echo -e " ${GREEN}ready${NC}"

echo
echo -e "${BLUE}Step 5: Running database migrations...${NC}"
docker compose exec -T api alembic upgrade head

echo
echo -e "${BLUE}Step 6: Setting up Zitadel applications...${NC}"
# Without this, the setup script reads the volume of a checkout named ontokit-api.
ZITADEL_DATA_VOLUME="${ZITADEL_DATA_VOLUME:-${PROJECT_NAME}_zitadel_data}" \
    "${SCRIPT_DIR}/setup-zitadel.sh" --update-env

echo
echo -e "${BLUE}Step 7: Recreating API containers with new credentials...${NC}"
docker compose up -d --force-recreate api worker
echo -e "${GREEN}API and worker containers recreated${NC}"

echo
echo -e "${GREEN}========================================${NC}"
echo -e "${GREEN}  Reset Complete!${NC}"
echo -e "${GREEN}========================================${NC}"
echo
echo -e "Next steps:"
echo -e "  1. Restart ontokit-web to pick up new credentials"
echo -e "  2. Sign in with admin@ontokit.localhost / Admin123!"
echo -e "  3. Create your user account through the login flow"
echo
