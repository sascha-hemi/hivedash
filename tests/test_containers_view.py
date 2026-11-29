"""Pure tests for app/containers_view.py - the Proxmox guest -> Docker host -> containers chain.
No DB, no network (mirrors test_merge.py)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.clients.containers import Container, container_from_docker_json, host_of
from app.clients.npm import ProxyHost
from app.clients.proxmox import Guest
from app.containers_view import attach_containers
from app.merge import build_dashboard


def guest(vmid, name, ips, status="running"):
    return Guest(vmid=vmid, name=name, node="pve", kind="lxc", status=status, cpu=0.1, mem=1, maxmem=2, ip_addresses=ips)


def host(id, forward_host, forward_port, domain=None):
    return ProxyHost(
        id=id, domain_names=[domain or f"svc{id}.example.com"], forward_scheme="http",
        forward_host=forward_host, forward_port=forward_port, enabled=True, online=True, ssl=True,
    )


def container(name, *, env="1", env_name="docker01", host_addr="10.0.0.20", ports=(), state="running", ips=(), source="portainer"):
    return Container(
        source=source, environment_id=env, environment_name=env_name, host=host_addr, name=name,
        image=f"{name}:latest", state=state, status="Up 2 hours", ports=list(ports), ip_addresses=list(ips),
    )


def run(hosts, guests, containers):
    return attach_containers(build_dashboard(hosts, guests, None, None), guests, containers)


def test_no_containers_changes_nothing():
    merged = build_dashboard([host(1, "10.0.0.5", 80)], [guest(100, "web", ["10.0.0.5"])], None, None)
    out = attach_containers(merged, [guest(100, "web", ["10.0.0.5"])], [])
    assert out["services"] == merged["services"] and out["infrastructure"] == merged["infrastructure"]
    assert out["docker_hosts"] == []


def test_containers_listed_on_the_guest_their_docker_host_runs_as():
    # the Docker host 10.0.0.20 is the Proxmox guest "docker01" - no proxy host points at it
    out = run([], [guest(200, "docker01", ["10.0.0.20"])], [container("plex"), container("old", state="exited")])
    tile = out["infrastructure"][0]
    assert [c["name"] for c in tile["containers"]] == ["plex", "old"], "running first"
    assert out["docker_hosts"] == []


def test_docker_host_matched_by_guest_name_and_fqdn():
    guests = [guest(200, "Docker01", [])]  # no guest agent -> no IPs, name is all we have
    for address in ("docker01", "docker01.lan"):
        out = run([], guests, [container("plex", host_addr=address)])
        assert [c["name"] for c in out["infrastructure"][0]["containers"]] == ["plex"], address


def test_proxy_host_tied_to_the_container_publishing_its_port():
    # NPM -> 10.0.0.20:8096; the guest at that address runs two containers, one publishes 8096
    guests = [guest(200, "docker01", ["10.0.0.20"])]
    containers = [container("jellyfin", ports=[8096]), container("sonarr", ports=[8989])]
    out = run([host(1, "10.0.0.20", 8096)], guests, containers)
    svc = out["services"][0]
    assert svc["vm"]["vmid"] == 200, "still merged with its guest as before"
    assert svc["container"]["name"] == "jellyfin"
    assert svc["container_siblings"] == 1, "sonarr runs next to it"
    assert "containers" not in svc, "a specific match replaces the guest's whole list"
    assert out["infrastructure"] == []


def test_proxy_host_using_guest_name_still_finds_the_container():
    # forward_host is the guest's hostname while the manager reports the host by IP
    guests = [guest(200, "docker01", ["10.0.0.20"])]
    out = run([host(1, "docker01", 8096)], guests, [container("jellyfin", ports=[8096])])
    assert out["services"][0]["container"]["name"] == "jellyfin"


def test_proxy_host_forwarding_straight_to_a_container_name_or_ip():
    # NPM in the same Docker network: forward_host is the container itself, no published port
    containers = [container("authentik_server", ips=["172.18.0.5"]), container("other")]
    out = run([host(1, "Authentik_Server", 9000), host(2, "172.18.0.5", 9000)], [], containers)
    assert [s.get("container", {}).get("name") for s in out["services"]] == ["authentik_server"] * 2


def test_service_without_a_specific_container_shows_its_guests_list():
    # the proxy host targets a port no container publishes (something running on the guest
    # itself) - the guest is folded into this tile, so its containers must show here
    guests = [guest(200, "docker01", ["10.0.0.20"])]
    out = run([host(1, "10.0.0.20", 22)], guests, [container("plex", ports=[32400])])
    svc = out["services"][0]
    assert "container" not in svc and [c["name"] for c in svc["containers"]] == ["plex"]


def test_same_port_on_two_docker_hosts_is_not_confused():
    guests = [guest(200, "docker01", ["10.0.0.20"]), guest(201, "docker02", ["10.0.0.21"])]
    containers = [
        container("web-a", env="1", host_addr="10.0.0.20", ports=[8080]),
        container("web-b", env="2", env_name="docker02", host_addr="10.0.0.21", ports=[8080]),
    ]
    out = run([host(1, "10.0.0.21", 8080)], guests, containers)
    assert out["services"][0]["container"]["name"] == "web-b"


def test_docker_host_that_is_no_guest_is_still_shown():
    # bare metal / another hypervisor: nothing to hang the containers on -> own entry
    out = run([], [guest(200, "unrelated", ["10.0.0.5"])], [container("plex", env_name="nas", host_addr="10.0.0.99")])
    assert "containers" not in out["infrastructure"][0]
    assert len(out["docker_hosts"]) == 1
    dh = out["docker_hosts"][0]
    assert (dh["name"], dh["host"], dh["source"]) == ("nas", "10.0.0.99", "portainer")
    assert [c["name"] for c in dh["containers"]] == ["plex"]


def test_original_merged_dict_not_mutated():
    guests = [guest(200, "docker01", ["10.0.0.20"])]
    merged = build_dashboard([host(1, "10.0.0.20", 8096)], guests, None, None)
    before = repr(merged)
    attach_containers(merged, guests, [container("jellyfin", ports=[8096])])
    assert repr(merged) == before


def test_host_of():
    assert host_of("tcp://10.0.0.5:9001") == "10.0.0.5"
    assert host_of("https://docker.lan/") == "docker.lan"
    assert host_of("10.0.0.7:2375") == "10.0.0.7"
    # a local socket / loopback says nothing about where the host is reachable
    assert host_of("unix:///var/run/docker.sock") is None
    assert host_of("http://localhost:9000") is None
    assert host_of("") is None and host_of(None) is None


def test_container_from_docker_json_both_casings():
    docker_style = {
        "Names": ["/plex"], "Image": "plexinc/pms", "State": "Running", "Status": "Up 3 hours",
        "Ports": [{"PrivatePort": 32400, "PublicPort": 32400, "Type": "tcp"}, {"PrivatePort": 1900, "Type": "udp"},
                  {"PrivatePort": 32400, "PublicPort": 32400, "Type": "tcp", "IP": "::"}],
        "NetworkSettings": {"Networks": {"bridge": {"IPAddress": "172.17.0.2"}}},
    }
    c = container_from_docker_json(docker_style, source="portainer", environment_id="1", environment_name="e", host="h")
    assert (c.name, c.state, c.ports, c.ip_addresses) == ("plex", "running", [32400], ["172.17.0.2"])

    camel = {"names": ["/plex"], "image": "plexinc/pms", "state": "exited", "status": "Exited (0)",
             "ports": [{"privatePort": 80, "publicPort": 8080}],
             "networkSettings": {"networks": {"proxy": {"ipAddress": "172.18.0.9"}}}}
    c = container_from_docker_json(camel, source="arcane", environment_id="0", environment_name="e", host=None)
    assert (c.name, c.state, c.ports, c.ip_addresses) == ("plex", "exited", [8080], ["172.18.0.9"])

    assert container_from_docker_json({"Image": "x"}, source="s", environment_id="1", environment_name="e", host=None) is None


for name, fn in list(globals().items()):
    if name.startswith("test_"):
        fn()
print("All containers_view tests passed.")
