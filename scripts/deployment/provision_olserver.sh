#!/bin/bash
# This script is used to provision an ol-server node _before_ docker gets on it.
# It takes a few environment variables:
#
# DOCKER_USERS=""
# The users who will be able to use docker (space-separated)
#
# NEXUS_HOST="" (required)
# Hostname of the Nexus artifact repository that mirrors Docker's apt repo/GPG key
#
# PROMETHEUS_IP="" (required)
# IP of the Prometheus server allowed to scrape node-exporter (port 9100)
#
# MANUAL_NODE_EXPORTER=false
# Set to true to start node-exporter with `docker run`, for servers whose compose
# profile doesn't include the node-exporter service

echo "This script isn't complete and not ready to be run yet. Please run it line-by-line for now."
exit 1

wait_yn() {
    local prompt=$1

    while true; do
        read -p "$prompt (y/n) " yn
        case $yn in
            [Yy]* ) break;;
            [Nn]* ) exit 1;;
            * ) ;;
        esac
    done
}

: "${NEXUS_HOST:?NEXUS_HOST must be set to the Nexus repository hostname}"
: "${PROMETHEUS_IP:?PROMETHEUS_IP must be set to the Prometheus server IP}"

# Which distro/release are we running on? Supports debian and ubuntu.
DISTRO_ID=$(. /etc/os-release && echo "$ID")
case $DISTRO_ID in
    debian|ubuntu) ;;
    *) echo "Unsupported distro: '$DISTRO_ID' (expected debian or ubuntu)"; exit 1;;
esac
grep VERSION= /etc/os-release  # e.g. VERSION="13 (trixie)" or VERSION="24.04.3 LTS (Noble Numbat)"

# apt list --installed
sudo apt update

# Remove any old versions and install newer versions of Docker Engine and Docker Compose.
# See https://docs.docker.com/engine/install/debian/ and https://docs.docker.com/engine/install/ubuntu/
# for any possible changes.
docker_packages_to_remove=$(dpkg --get-selections docker.io docker-compose docker-compose-v2 docker-doc podman-docker containerd runc 2>/dev/null | cut -f1)
if [ -n "$docker_packages_to_remove" ]; then
    sudo apt remove $docker_packages_to_remove
fi

sudo apt install \
    ca-certificates \
    curl \
    gnupg \
    lsb-release

# Add Docker's official GPG key:
sudo apt update
sudo apt install ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://${NEXUS_HOST}/repository/raw-oss-mirror/mirrored-objects/download.docker.com/linux/${DISTRO_ID}/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc

# Add the repository to Apt sources:
sudo tee /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://${NEXUS_HOST}/repository/apt-docker-${DISTRO_ID}-proxy/
Suites: $(. /etc/os-release && echo "$VERSION_CODENAME")
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
sudo apt update

# apparmor is REQUIRED on Internet Archive servers
sudo apt install -y \
    apparmor \
    containerd.io \
    docker-ce \
    docker-ce-cli \
    docker-buildx-plugin \
    docker-compose-plugin

docker --version        # 29.x.x
docker compose version  # v5.x.x
sudo systemctl status docker | head -n 20

# See "Nexus Artifact Repository User Documentation" in google docs for what to put here
sudo tee /etc/docker/daemon.json > /dev/null <<EOF
{
  "registry-mirrors": ["https://${NEXUS_HOST}:48080"]
}
EOF
sudo systemctl restart docker

# Give certain users access to docker commands
DOCKER_USERS="nagios $DOCKER_USERS"
for user in $DOCKER_USERS; do
    sudo usermod -aG docker $user
done

sudo groupadd --system openlibrary
sudo useradd --no-log-init --system --gid openlibrary --create-home openlibrary

sudo git config --global init.defaultBranch master

## Set up node exporter for prometheus monitoring
# The new configs
sudo tee /etc/ferm/input/node-exporter.conf > /dev/null <<EOF
saddr ${PROMETHEUS_IP} proto tcp dport 9100 ACCEPT;
EOF

sudo systemctl restart ferm
sudo systemctl restart docker

MANUAL_NODE_EXPORTER=${MANUAL_NODE_EXPORTER:-'false'}
if [[ $MANUAL_NODE_EXPORTER == 'true' ]]; then
    # Start node exporter
    # Keep in sync with node-exporter in compose.production.yaml (see tests/test_docker_compose.py)
    ## TEST-START: test_provision_node_exporter_matches_production
    sudo docker run -d \
      --name node-exporter \
      --restart unless-stopped \
      --hostname "$HOSTNAME" \
      --network host \
      --pid host \
      -v /proc:/host/proc:ro \
      -v /sys:/host/sys:ro \
      -v /:/host:ro \
      --log-opt max-size=512m \
      --log-opt max-file=4 \
      prom/node-exporter:v1.13.1 \
      --path.procfs=/host/proc \
      --path.sysfs=/host/sys \
      --path.rootfs=/host \
      --collector.filesystem.mount-points-exclude='^/(sys|proc|dev|host|etc|run)($|/)'
    ## TEST-END: test_provision_node_exporter_matches_production
fi

# Here we need to run a deploy to get the commands
echo "Next, you will need to run the deploy script to get olsystem and openlibrary"
echo "onto the server."
echo ""
echo "For olsystem, run:"
echo "SERVERS=<server> ./scripts/deployment/deploy.sh olsystem"
echo ""
echo "For openlibrary, you will need to choose the tag for the last deploy to"
echo "pass the olbase image check. Find that at https://github.com/internetarchive/openlibrary/releases ,"
echo "and then run:"
echo "SERVERS=<server> GIT_BRANCH='deploy-2026-04-21-at-19-56' ./scripts/deployment/deploy.sh openlibrary"
wait_yn "Enter 'y' once you have run the deploy script and have olsystem and openlibrary on the server."

echo "Next, you will need to patch deploy the PR that adds <server> to the compose files' profiles."
echo "Run:"
echo "SERVERS=<server> PATCH_ON=host ./scripts/deployment/patchdeploy.sh <pr_number>"
wait_yn "Enter 'y' once you have patch deployed the PR that adds <server> to the compose files."

# Setup docker ferm rules for internal-only servers
# Note: This is a bit of an anti-pattern ; we should be using docker, not ferm to manage
# container network access. That would let us use expose/ports from our docker compose file
# to determine what's public. But we'd need a cross-cluster network managed by swarm to
# do that.
PUBLIC_FACING=${PUBLIC_FACING:-'false'}
if [[ $PUBLIC_FACING != 'true' ]]; then
    echo "*** Setting up ferm rules for internal-only servers. ***"
    echo "*** This server will not be accessible from the internet. ***"
    sudo mkdir -p /etc/ferm/docker-user/
    sudo cp /opt/olsystem/etc/ferm/docker-user/ferm.rules /etc/ferm/docker-user/ferm.rules
    sudo service ferm restart
    sudo service docker restart
fi

echo "To start everything up, run:"
echo "SERVERS=<server> ./scripts/deployment/deploy.sh images"
echo "SERVERS=<server> ./scripts/deployment/restart_servers.py"

# TODO: For ol-www1 and ol-home0, follow instructions in https://github.com/internetarchive/olsystem/wiki/Solr-Re%E2%80%90Indexing#setting-up-trending-nginx-log-access
