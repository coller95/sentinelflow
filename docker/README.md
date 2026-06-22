# SentinelFlow on Docker

Run the whole headless WC3 fleet in containers — **container-per-instance**, one
shared GPU, one bridge network. Portable across hosts: the same image runs on the
current Intel **Iris Xe** box and on an **Arc A770** box (both Intel → same Mesa
ANV / Vulkan path, so **zero code change** — only the GPU you mount differs).

## What's in the image vs. what you bring

- **In the image:** wine 11.11 (built from source), sway + grim + Xwayland, the
  Mesa Vulkan stack, the Python control plane, and the repo code.
- **You bring (bind-mount):** the **golden WINEPREFIX with WC3** (copyright + ~3G,
  never baked in). Point `SF_GOLDEN` at it; each instance copies it to its own
  writable prefix at first boot (idempotent, persisted in a volume).

## GPU — Intel, not nvidia

This is **not** an nvidia setup; there is **no** nvidia-container-toolkit. GPU
"enable" = passing the DRM nodes: `devices: [ /dev/dri:/dev/dri ]` (already in
`docker-compose.yml`). Containers run as **root**, so `/dev/dri/renderD128` is
accessible regardless of the host's `render` gid.

WC3 renders through **DXVK (D3D8→Vulkan)** on the Intel ANV driver, not wined3d
(D3D→OpenGL) — DXVK explicitly skips the llvmpipe CPU adapter, so it never
silently falls back to software. The DXVK install + a `DXVK_FRAME_RATE` cap
(default 30fps) are wired into the image (`SF_DXVK`, default on); the cap matters
because headless WC3 is otherwise uncapped and spins a CPU core. Verify the
adapter in `/state/war3_d3d9.log` (`Skipping CPU adapter: llvmpipe` + the Intel
device). `SF_DXVK=0` reverts to wined3d.

CPU note: the load is wine (war3.exe) + the cv2 anchor-detection loop (python),
NOT software rendering (sway/Xwayland sit ~1%). Tune with `DXVK_FRAME_RATE`
(lower = less war3 CPU) and `TWIN_INTERVAL` (higher = less detection CPU). A
bigger GPU does not reduce this — it is CPU-bound by nature.

- **Native Linux host (Iris Xe or A770):** native ANV → full GPU speed.
- **Windows host via WSL2 / Docker Desktop:** `/dev/dri` exists but is backed by
  Dozen (Vulkan-on-D3D12) — it works but is *translated*, no native A770 perf.
  Native-Linux on the A770 box is the fast path.

## Build

Default build compiles wine from source — **slow first build (~30 min)**, fully
self-contained (works on a bare host), cached after:

```sh
docker compose build
```

**Fast LOCAL iteration** (reuse an already-built `/opt/wine`):

```sh
tar -C /opt -I 'zstd -10' -cf wine-opt.tar.zst wine
docker compose build --build-arg WINE_STAGE=wine-prebuilt
```

## Run

```sh
SF_GOLDEN=~/.wine docker compose up -d            # daemon + sf1 + sf2
docker compose logs -f sf1                        # watch an instance boot
curl http://localhost:9000/api/fleet | jq         # daemon: live fleet status
```

Open the dashboard at `http://localhost:9000`. Autonomous self-play:

```sh
SF_GOLDEN=~/.wine SF_AUTOPLAY=play docker compose up -d
```

Drive a single instance over its REST (the debug client, run inside a container):

```sh
docker compose exec sf1 /app/sf ctl sf1 phase
```

## Lifecycle is `docker compose`, not the daemon's up/down

The daemon's **play / recon / offline / behaviour** actions work (they reach
instances over `sf-net`). Its **up/down** buttons do **not** — instance lifecycle
in Docker is `docker compose up/down/scale`, not host netns creation. To add more
instances, copy the `sf2` service block (new name, new `10.0.0.<octet>`, new
prefix volume).

## Networking

Docker gives each container its own netns + veth, so `net.sh`'s host bridge/netns
is unused here. All instances share the user-defined `sf-net` bridge
(`10.88.0.0/24` — deliberately NOT `10.0.0.0/24`, which would collide with a
bare-metal `br-sf` on the same host) — one L2 domain, so WC3's
`255.255.255.255` LAN-discovery broadcast floods between them exactly like the
bare-metal `br-sf`. Each instance
adds the limited-broadcast route on boot (needs `cap_add: NET_ADMIN`, already
set).

If instances don't discover each other's games, the host may be filtering bridged
frames — on the **host**:

```sh
sudo sysctl -w net.bridge.bridge-nf-call-iptables=0
```

## Knobs

| Env | Default | Meaning |
|-----|---------|---------|
| `SF_GOLDEN` | `/home/ubuntu/.wine` | host path to the golden WINEPREFIX (bind-mounted ro at `/golden`) |
| `SF_AUTOPLAY` | *(off)* | plan to self-drive on boot (`game` / `recon` / `play`) |
| `DRM_NODE` | `/dev/dri/renderD128` | GPU render node inside the container |
| `SFD_PORT` | `9000` | daemon port published on the host |
| `SF_DXVK` | `1` | DXVK (D3D→Vulkan); `0` reverts to wined3d (D3D→OpenGL) |
| `DXVK_FRAME_RATE` | `30` | WC3 fps cap (lower = less war3.exe CPU) |
| `DXVK_FILTER_DEVICE_NAME` | *(unset)* | pin the Vulkan GPU if DXVK picks wrong (e.g. `Iris`, `Arc`) |
| `TWIN_INTERVAL` | `3` | cv2 detection tick seconds (higher = less python CPU) |
| `WINE_STAGE` | `wine-source` | build arg: `wine-prebuilt` for the fast local path |
