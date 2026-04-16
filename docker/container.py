#!/usr/bin/env python3

# Copyright (c) 2022-2026, The Isaac Lab Project Developers (https://github.com/isaac-sim/IsaacLab/blob/main/CONTRIBUTORS.md).
# All rights reserved.
#
# SPDX-License-Identifier: BSD-3-Clause

import argparse
import shutil
from urllib.parse import urlparse
from pathlib import Path

from utils import ContainerInterface, x11_utils


def _normalize_proxy_url(proxy: str) -> str:
    """Normalize a proxy string into a URL form usable by common tooling.

    Args:
        proxy: Proxy address, e.g. "127.0.0.1:7890" or "http://127.0.0.1:7890".

    Returns:
        Proxy URL string, e.g. "http://127.0.0.1:7890".
    """
    proxy = proxy.strip()
    if "://" not in proxy:
        return f"http://{proxy}"
    return proxy


def _proxy_url_for_build(proxy_url: str) -> str:
    """Convert a runtime proxy URL to a build-time reachable proxy URL.

    Docker build steps run inside an isolated build container. If the proxy points to 127.0.0.1/localhost,
    that would refer to the build container itself (not the host), so we rewrite it to host.docker.internal.
    """
    parsed = urlparse(proxy_url)
    hostname = parsed.hostname
    if hostname in {"127.0.0.1", "localhost"}:
        # Preserve port, username/password if any, and scheme.
        # Replace only the hostname portion inside netloc.
        new_netloc = parsed.netloc.replace(hostname, "host.docker.internal", 1)
        return parsed._replace(netloc=new_netloc).geturl()
    return proxy_url


def _apply_proxy_environ(environ: dict[str, str], proxy: str, no_proxy: str | None = None) -> None:
    """Apply proxy variables into the docker-compose subprocess environment.

    This configures:
    - Runtime proxy vars: HTTP_PROXY/HTTPS_PROXY (+ lowercase)
    - Build-time proxy vars: DOCKER_BUILD_HTTP_PROXY/DOCKER_BUILD_HTTPS_PROXY (+ lowercase)
    """
    proxy_url = _normalize_proxy_url(proxy)
    build_proxy_url = _proxy_url_for_build(proxy_url)

    # Runtime (docker compose service environment).
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        environ[key] = proxy_url

    # Build-time (docker compose build args).
    environ["DOCKER_BUILD_HTTP_PROXY"] = build_proxy_url
    environ["DOCKER_BUILD_HTTPS_PROXY"] = build_proxy_url
    environ["docker_build_http_proxy"] = build_proxy_url
    environ["docker_build_https_proxy"] = build_proxy_url

    if no_proxy is not None:
        for key in ("NO_PROXY", "no_proxy"):
            environ[key] = no_proxy
        environ["DOCKER_BUILD_NO_PROXY"] = no_proxy
        environ["docker_build_no_proxy"] = no_proxy


def parse_cli_args() -> argparse.Namespace:
    """Parse command line arguments.

    This function creates a parser object and adds subparsers for each command. The function then parses the
    command line arguments and returns the parsed arguments.

    Returns:
        The parsed command line arguments.
    """
    parser = argparse.ArgumentParser(description="Utility for using Docker with Isaac Lab.")

    # We have to create separate parent parsers for common options to our subparsers
    parent_parser = argparse.ArgumentParser(add_help=False)
    parent_parser.add_argument(
        "profile", nargs="?", default="base", help="Optional container profile specification. Example: 'base' or 'ros'."
    )
    parent_parser.add_argument(
        "--files",
        nargs="*",
        default=None,
        help=(
            "Allows additional '.yaml' files to be passed to the docker compose command. These files will be merged"
            " with 'docker-compose.yaml' in their provided order."
        ),
    )
    parent_parser.add_argument(
        "--env-files",
        nargs="*",
        default=None,
        help=(
            "Allows additional '.env' files to be passed to the docker compose command. These files will be merged with"
            " '.env.base' in their provided order."
        ),
    )
    parent_parser.add_argument(
        "--suffix",
        nargs="?",
        default=None,
        help=(
            "Optional docker image and container name suffix.  Defaults to None, in which case, the docker name"
            " suffix is set to the empty string. A hyphen is inserted in between the profile and the suffix if"
            ' the suffix is a nonempty string.  For example, if "base" is passed to profile, and "custom" is'
            " passed to suffix, then the produced docker image and container will be named ``isaac-lab-base-custom``."
        ),
    )
    parent_parser.add_argument(
        "--info",
        action="store_true",
        help="Print the container interface information. This is useful for debugging purposes.",
    )
    parent_parser.add_argument(
        "--proxy",
        nargs="?",
        default=None,
        help=(
            "Set HTTP(S) proxy for both build and run, e.g. '127.0.0.1:7890' or 'http://127.0.0.1:7890'. "
            "This sets HTTP_PROXY/HTTPS_PROXY and lowercase variants."
        ),
    )
    parent_parser.add_argument(
        "--clash-proxy",
        action="store_true",
        help="Shortcut for '--proxy 127.0.0.1:7890' (Clash default HTTP proxy port).",
    )
    parent_parser.add_argument(
        "--no-proxy",
        nargs="?",
        default=None,
        help=(
            "Optional NO_PROXY list (comma-separated). If provided alongside --proxy/--clash-proxy, sets "
            "NO_PROXY/no_proxy. Example: 'localhost,127.0.0.1,::1'."
        ),
    )

    # Actual command definition begins here
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser(
        "build",
        help="Build the docker image without creating the container.",
        parents=[parent_parser],
    )
    subparsers.add_parser(
        "start",
        help="Build the docker image and create the container in detached mode.",
        parents=[parent_parser],
    )
    subparsers.add_parser(
        "enter", help="Begin a new bash process within an existing Isaac Lab container.", parents=[parent_parser]
    )
    config = subparsers.add_parser(
        "config",
        help=(
            "Generate a docker-compose.yaml from the passed yamls, .envs, and either print to the terminal or create a"
            " yaml at output_yaml"
        ),
        parents=[parent_parser],
    )
    config.add_argument(
        "--output-yaml", nargs="?", default=None, help="Yaml file to write config output to. Defaults to None."
    )
    subparsers.add_parser(
        "copy", help="Copy build and logs artifacts from the container to the host machine.", parents=[parent_parser]
    )
    subparsers.add_parser("stop", help="Stop the docker container and remove it.", parents=[parent_parser])

    # parse the arguments to determine the command
    args = parser.parse_args()

    return args


def main(args: argparse.Namespace):
    """Main function for the Docker utility."""
    # check if docker is installed
    if not shutil.which("docker"):
        raise RuntimeError(
            "Docker is not installed! Please check the 'Docker Guide' for instruction: "
            "https://isaac-sim.github.io/IsaacLab/source/deployment/docker.html"
        )

    # creating container interface
    ci = ContainerInterface(
        context_dir=Path(__file__).resolve().parent,
        profile=args.profile,
        yamls=args.files,
        envs=args.env_files,
        suffix=args.suffix,
    )
    # Apply proxy settings early so they affect compose interpolation, build args, and service env.
    if args.clash_proxy and args.proxy is not None:
        raise RuntimeError("Please pass only one of '--clash-proxy' or '--proxy'.")
    if args.clash_proxy:
        _apply_proxy_environ(ci.environ, "127.0.0.1:7890", no_proxy=args.no_proxy)
    elif args.proxy is not None:
        _apply_proxy_environ(ci.environ, args.proxy, no_proxy=args.no_proxy)
    if args.info:
        print("[INFO] Printing container interface information...\n")
        ci.print_info()
        return

    print(f"[INFO] Using container profile: {ci.profile}")
    if args.command == "build":
        # check if x11 forwarding is enabled
        x11_outputs = x11_utils.x11_check(ci.statefile)
        # if x11 forwarding is enabled, add the x11 yaml and environment variables
        if x11_outputs is not None:
            (x11_yaml, x11_envar) = x11_outputs
            ci.add_yamls += x11_yaml
            ci.environ.update(x11_envar)
        # build the image
        ci.build()
    elif args.command == "start":
        # check if x11 forwarding is enabled
        x11_outputs = x11_utils.x11_check(ci.statefile)
        # if x11 forwarding is enabled, add the x11 yaml and environment variables
        if x11_outputs is not None:
            (x11_yaml, x11_envar) = x11_outputs
            ci.add_yamls += x11_yaml
            ci.environ.update(x11_envar)
        # start the container
        ci.start()
    elif args.command == "enter":
        # refresh the x11 forwarding
        x11_utils.x11_refresh(ci.statefile)
        # enter the container
        ci.enter()
    elif args.command == "config":
        ci.config(args.output_yaml)
    elif args.command == "copy":
        ci.copy()
    elif args.command == "stop":
        # stop the container
        ci.stop()
        # cleanup the x11 forwarding
        x11_utils.x11_cleanup(ci.statefile)
    else:
        raise RuntimeError(f"Invalid command provided: {args.command}. Please check the help message.")


if __name__ == "__main__":
    args_cli = parse_cli_args()
    main(args_cli)
