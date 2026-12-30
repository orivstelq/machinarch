# Installation and quickstart

## Prerequisites

The release supports CPython 3.12 and pins 3.12.16 for the verified setup. Use uv 0.13.13 or a compatible newer version. A source workstation build also uses Node.js 24.14.1 and npm 11.11. Tested Python platforms are Linux, Apple Silicon macOS, and Windows. The browser verification uses Chromium. The lock selects the official PyTorch CPU index on Linux and Windows and the native PyPI wheel on macOS. CPU is the default.

On macOS, use a native ARM64 terminal and Python when running on Apple Silicon. Optional MPS requires a supported Mac and can produce small numerical differences. For Windows, the source commands below also work from PowerShell with Git, uv, npm and Node in PATH. An isolated environment's executable is `Scripts\machinarch.exe` on Windows and `bin/machinarch` on macOS and Linux.

## Source install

From the v1.1.0 checkout, run the following commands.

```sh
uv sync --locked
npm --prefix workstation ci
npm --prefix workstation run build
uv run --no-sync machinarch check-config --config machinarch.toml
uv run --no-sync machinarch doctor
uv run --no-sync machinarch train synthetic --detector pca
uv run --no-sync machinarch serve --host 127.0.0.1 --port 8765
```

Open `http://127.0.0.1:8765/workstation`. Read the credential from the private CLI-generated file and paste it into the local prompt. Select **Synthetic process**, **PCA**, **Test**, and **CPU**. Choose **Open replay**, then **Start** or **Step**. Select a faster speed for inspection if desired. Refresh clears the browser's in-memory credential. A fresh authenticated browser can reconnect to the current session.

The production build also serves the public overview at `/` and the recorded example at `/demo/`. These pages require no bearer credential, do not call the API, and are separately [exportable as static files](presentation.md). Direct workstation access and the private API are unchanged.

## Wheel install

Download the wheel, source archive and unsigned SHA256SUMS from [v1.1.0](https://github.com/orivstelq/machinarch/releases/tag/v1.1.0) into a new directory. Verify both archives there. Compare the tag commit with the revision shown by GitHub. Checksums detect altered bytes relative to the downloaded manifest. They do not establish publisher identity. To build locally instead, use `uv build --no-build-isolation` after building the frontend and use both outputs from the same build.

The source distribution supplies the configuration and locked runtime dependency set. The wheel supplies the application and workstation assets. The wheel workflow uses neither Node nor the original Git checkout.

```sh
shasum -a 256 -c SHA256SUMS
release_commit=$(git ls-remote https://github.com/orivstelq/machinarch.git 'refs/tags/v1.1.0^{}' | cut -f1)
test -n "$release_commit" || exit 1
tar -xzf machinarch-1.1.0.tar.gz
uv sync --project machinarch-1.1.0 --locked --no-dev --no-install-project
uv pip install --python machinarch-1.1.0/.venv --no-deps machinarch-1.1.0-py3-none-any.whl
cd machinarch-1.1.0
.venv/bin/machinarch check-config --config machinarch.toml
.venv/bin/machinarch doctor
.venv/bin/machinarch train synthetic --detector pca --revision "$release_commit"
.venv/bin/machinarch serve --host 127.0.0.1 --port 8765
```

The commit is used only to record synthetic run provenance. If working from copied archives, use the full release commit as `--revision`. On Windows use `.\.venv\Scripts\machinarch.exe`.

Open and authenticate to the same loopback URL as for the source workflow. Ctrl+C requests orderly shutdown and removes the active credential file. The wheel archive is substantially smaller than the installed environment, which includes PyTorch and the other runtime dependencies.

## Advanced MetroPT-3 workflow

Run these from a Git checkout with the locked source environment. Dataset acquisition contacts UCI explicitly. Ingest and verify use the local registry.

```sh
uv run --no-sync machinarch dataset fetch metropt3
uv run --no-sync machinarch dataset verify metropt3
uv run --no-sync machinarch dataset ingest metropt3 --revision "$(git rev-parse HEAD)"
uv run --no-sync machinarch dataset inspect metropt3
uv run --no-sync machinarch benchmark metropt3 --exploratory-source-clock
uv run --no-sync machinarch runs list
```

The classical benchmark fits all four classical models and the references. To fit the primary TCN separately, use the following commands and replace `NEURAL_RUN_ID` with the printed ID.

```sh
uv run --no-sync machinarch train metropt3 --detector tcn-autoencoder --device cpu --seed 1749 --exploratory-source-clock
uv run --no-sync machinarch score --run NEURAL_RUN_ID
uv run --no-sync machinarch evaluate --run NEURAL_RUN_ID
```

For a three-seed comparison, use the completed classical benchmark ID in `uv run --no-sync machinarch benchmark metropt3 --neural --classical-run CLASSICAL_RUN_ID --exploratory-source-clock`. Run this in a fresh local run registry when reproducing the study. Existing ledgers enforce frozen test identity, weights and thresholds. Inspect finished runs with `machinarch runs inspect RUN_ID` and compare replay with `machinarch stream metropt3 --run RUN_ID --detector pca --verify-offline`. Use a detector present in the selected run.

The optional source-local matching flag preserves the unresolved annotation assumption. [Dataset provenance](datasets.md) · [Evaluation](evaluation.md)

## Build from the source archive

The release source distribution includes the production frontend and can be installed with `uv sync --locked --no-dev`. To rebuild frontend assets from source, run `npm --prefix workstation ci` and `npm --prefix workstation run build`, then `uv build --no-build-isolation`. Wheel-byte reproducibility is not assumed.


## Opening previous model artifacts

The 1.1.0 loader accepts the 0.1.0, 0.2.0, 1.0.0 and 1.1.0rc1 classical and neural artifact formats for the existing frozen protocols. It checks numerical dependency versions, tensor or array layout, model metadata digest, training identity and protocol identity. Keep the original run directory and manifests intact. A different numerical dependency set requires the original locked environment.
