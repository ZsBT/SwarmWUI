[![Docker Image](https://github.com/ZsBT/SwarmWUI/actions/workflows/docker-build-push.yml/badge.svg)](https://github.com/ZsBT/SwarmWUI/actions/workflows/docker-build-push.yml)

# Docker Swarm UI: Project Guide

## Project Overview

A docker container that has `/var/run/docker.sock` mounted and manages docker swarm 
services via a responsive web user interface.

A REST API backend exposing Docker Swarm management endpoints.
Communicates with the Docker daemon via `/var/run/docker.sock`.

The application source is kept in `src/`: `src/backend.py` provides the Flask API and `src/index.html` is the single-page Vue + Bootstrap frontend. Project documentation remains at the repository root.

The active frontend tab is refreshed on load, when selected, and every minute while
auto-refresh is enabled. Tables can be sorted by their primary operational fields.

## Key notes

- No authentication needed
- http only, no ssl
- use existing modules ( builtin + externals ) if needed, we don't have to write everything from scratch
- use web searches only when really neccessary

## Working method

- Work on one task only at a time that is explicitly asked
- Backend.md contains the final technical description of the backend: endpoints, request and response specs
- Backend-notes.md is for the notes of the backend creation process - reasoning, TODOs, know-hows, in-depth coding details
- Frontend.md contains the final technical description of the frontend: modals, features, layout
- Frontend-notes.md is for the notes of the frontend creation process - reasoning, TODOs, know-hows, in-depth coding details

Update all four MD files after each coding task (except bugfixes) if something relevant has changed.

## Current status

- [X] kick-start: initial draft of requirements in MD files
- [X] high-level design (HLD)
- [X] backend coding
    - [X] services
    - [X] nodes
    - [X] stacks
    - [X] Swagger API documentation
    - [X] node labels
- [X] frontend coding
    - [X] Basic Structure & Vue Integration
    - [X] Modals & Functionality
- [X] CI
    - [X] Dockerfile
    - [X] Github+Gitea action workflow
