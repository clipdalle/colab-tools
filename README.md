# colab-tools

Utilities for working smoothly with `google-colab-cli`, including **`colab-adopt`** to adopt browser-opened Colab `[?]` GPU runtimes (`G4` / `A100` / `H100` / `L4`) directly into `google-colab-cli` and cleanly unassign orphaned `[?]` web runtimes.

---

## Why This Exists (`colab new --gpu` 503 Workaround)

In `google-colab-cli` (e.g. `0.8.0`), running `colab new --gpu G4` / `A100` / `L4` sends `POST /tun/m/assign` through a backend gateway with a strict ~30-second timeout (`googlecolab/google-colab-cli` Issues `#236` / `#282` / `#296`), frequently failing with **`HTTP 503 Service Unavailable`** even when your account has valid Compute Units and the Colab Web UI provisions the exact same GPU cleanly.

**How `colab-adopt` solves it:**
1. `GET /tun/m/assignments` returns all active runtimes on your account — **including `[?]` sessions opened in the Colab browser UI** — along with their live `runtimeProxyInfo` (`token` + `url`).
2. `colab-adopt` binds any `[?]` runtime into `colab-cli`'s own `StateStore` (`sessions.json`, `0o600` permissions, file-locked).
3. Once adopted, `colab-cli`'s `get_session()` refreshes proxy tokens automatically, so **`colab exec`, `colab ssh`, `colab upload`, `colab download`, and `colab stop`** all work 100% natively!

---

## Quick Start

### 1. Install

```bash
git clone git@github.com:clipdalle/colab-tools.git
cd colab-tools
./install.sh
```

`colab-adopt` automatically locates `google-colab-cli`'s Python virtualenv (`~/.local/share/google-colab-cli-venv/bin/python` or from `which colab`). You can also override it via `COLAB_CLI_PYTHON=/path/to/python`.

### 2. Provision GPU in Browser -> Adopt into CLI

1. Open [colab.research.google.com](https://colab.research.google.com) in your browser and connect to a GPU runtime (`G4` / `A100` / `H100` / `L4`).
2. List active runtimes from your terminal:
   ```bash
   colab-adopt list
   ```
3. Adopt the browser runtime (auto-selects unadopted GPU runtime and assigns a short name like `g4`, `a100`, `l4`, or pass `-n <name>`):
   ```bash
   colab-adopt adopt
   # Or specify name / endpoint explicitly:
   colab-adopt adopt -n g4
   colab-adopt adopt gpu-g4-s-xxxx -n g4
   ```
4. Use all native `colab` commands immediately:
   ```bash
   colab exec -s g4 "nvidia-smi"
   colab ssh -s g4
   colab upload -s g4 local_file.tar /content/
   colab stop -s g4
   ```

### 3. Stop Orphaned `[?]` Web Runtimes (Stop CU Billing)

Standard `colab stop -s <endpoint>` cannot stop unadopted `[?]` web runtimes. Use `colab-adopt unassign`:

```bash
# Unassign a specific [?] endpoint (or prefix)
colab-adopt unassign gpu-l4-s-xxxx -y

# Unassign ALL unadopted [?] web GPU/TPU runtimes
colab-adopt unassign --all-web-gpu
```

### 4. Multi-Account Profiles (e.g. `colab2`)

Pass `--profile-home` pointing to your isolated account home directory (sets `HOME`, `XDG_CONFIG_HOME`, and `XDG_DATA_HOME` before loading `colab_cli`):

```bash
colab-adopt --profile-home ~/.colab_profiles/acct2 list
colab-adopt --profile-home ~/.colab_profiles/acct2 adopt -n g4
colab-adopt --profile-home ~/.colab_profiles/acct2 unassign --all-web-gpu -y
```

---

## Security & Hygiene

- Never logs or prints OAuth tokens or runtime proxy tokens.
- Uses `colab_cli.state.StateStore` directly (`0o600` file permissions + `filelock`).
- Zero third-party dependencies beyond the existing `google-colab-cli` virtualenv.
