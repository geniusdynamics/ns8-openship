#!/bin/bash

#
# Copyright (C) 2026 Genius Dynamics
# SPDX-License-Identifier: GPL-3.0-or-later
#

# Terminate on error
set -e

# Prepare variables for later use
images=()
# The image will be pushed to GitHub container registry
repobase="${REPOBASE:-ghcr.io/geniusdynamics}"
# Configure the image name
reponame="openship"
# Node.js 25+ no longer ships Corepack, install it from npm
# renovate: datasource=npm packageName=corepack
corepack_version=0.36.0
# OpenShip self-hosted stack. The upstream docker/docker-compose.yml pulls
# ghcr.io/oblien/openship-{api,dashboard,edge}:${OPENSHIP_VERSION}.
# renovate: datasource=docker packageName=ghcr.io/oblien/openship-api
OPENSHIP_VERSION=2.1.1
# renovate: datasource=docker packageName=docker.io/postgres
POSTGRES_VERSION=16.16-alpine
# renovate: datasource=docker packageName=docker.io/redis
REDIS_VERSION=7.4.7-alpine

# The routing edge (ghcr.io/oblien/openship-edge:${OPENSHIP_VERSION}) is NOT
# part of v1. Upstream runs it with host networking on 80/443: a rootless NS8
# module user cannot bind those ports and they belong to NS8 Traefik anyway.
# v1 routes the dashboard through Traefik and keeps a reserved high port for a
# future edge (see docs/architecture.md).

# Create a new empty container image
container=$(buildah from scratch)

# Reuse existing nodebuilder-openship container, to speed up builds
if ! buildah containers --format "{{.ContainerName}}" | grep -q nodebuilder-openship; then
	echo "Pulling NodeJS runtime..."
	buildah from --name nodebuilder-openship -v "${PWD}:/usr/src:Z" docker.io/library/node:26.13.1-slim
	buildah run nodebuilder-openship sh -c "npm install -g corepack@${corepack_version} && corepack enable"
fi

echo "Build static UI files with node..."
buildah run \
	--workingdir=/usr/src/ui \
	--env="NODE_OPTIONS=--openssl-legacy-provider" \
	nodebuilder-openship \
	sh -c "yarn install && yarn build"

# Add imageroot directory to the container image
buildah add "${container}" imageroot /imageroot
buildah add "${container}" ui/dist /ui
# Setup the entrypoint, ask to reserve three TCP ports with the label and set a rootless container
# Select your image(s) with the label org.nethserver.images
# rootfull=0 === rootless container
# tcp-ports-demand=3: dashboard (Traefik target), API and the port reserved
# for a future routing edge (see docs/architecture.md)
# node:fwadm: the optional mail opens its SMTP/IMAP ports on the node firewall
buildah config --entrypoint=/ \
	--label="org.nethserver.authorizations=traefik@node:routeadm node:fwadm" \
	--label="org.nethserver.tcp-ports-demand=3" \
	--label="org.nethserver.rootfull=0" \
	--label="org.nethserver.min-core=3.0.0" \
	--label="org.nethserver.images=ghcr.io/oblien/openship-api:${OPENSHIP_VERSION} ghcr.io/oblien/openship-dashboard:${OPENSHIP_VERSION} docker.io/postgres:${POSTGRES_VERSION} docker.io/redis:${REDIS_VERSION}" \
	"${container}"
# Commit the image
buildah commit "${container}" "${repobase}/${reponame}"

# Append the image URL to the images array
images+=("${repobase}/${reponame}")

#
# Setup CI when pushing to Github.
# Warning! docker::// protocol expects lowercase letters (,,)
if [[ -n "${CI}" ]]; then
	# Set output value for Github Actions
	printf "images=%s\n" "${images[*],,}" >>"${GITHUB_OUTPUT}"
else
	# Just print info for manual push
	printf "Publish the images with:\n\n"
	for image in "${images[@],,}"; do printf "  buildah push %s docker://%s:%s\n" "${image}" "${image}" "${IMAGETAG:-latest}"; done
	printf "\n"
fi
