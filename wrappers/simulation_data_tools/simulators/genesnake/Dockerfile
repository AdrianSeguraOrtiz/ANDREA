FROM --platform=linux/amd64 python@sha256:e41613d42d4891e4930f79523f93f81bbc7632584ec65e36ab055f41a800b41e AS upstream

LABEL org.opencontainers.image.source="https://bitbucket.org/sonnhammergrni/genesnake/" \
      org.opencontainers.image.revision="87092e52d0ff2d71450a779bcb2981fb99d1aad5" \
      org.opencontainers.image.licenses="LGPL-3.0-or-later" \
      org.opencontainers.image.description="ANDREA GeneSNAKE simulation wrapper; unmodified pinned public upstream"

ENV GENESNAKE_HOME=/opt/genesnake \
    GENESNAKE_COMMIT=87092e52d0ff2d71450a779bcb2981fb99d1aad5 \
    GENESNAKE_ARCHIVE_SHA256=740e7b59cd6d9c8bfee5ff0f379e566f6a5b194b659587e4da3220428bf7da58 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONHASHSEED=0 \
    OPENBLAS_NUM_THREADS=1 \
    OMP_NUM_THREADS=1 \
    MKL_NUM_THREADS=1 \
    NUMEXPR_NUM_THREADS=1 \
    NUMBA_NUM_THREADS=1 \
    MPLCONFIGDIR=/tmp/matplotlib \
    NUMBA_CACHE_DIR=/tmp/numba

# Upstream lists unversioned requirements. Pin its complete dependency closure
# here, including build tooling, without introducing a separate lock file.
RUN printf '%s\n' \
      'numpy==1.26.4 --hash=sha256:666dbfb6ec68962c033a450943ded891bed2d54e6755e35e5835d63f4f6931d5' \
      'scipy==1.12.0 --hash=sha256:8b8066bce124ee5531d12a74b617d9ac0ea59245246410e19bca549656d9a40a' \
      'pandas==2.2.2 --hash=sha256:6d2123dc9ad6a814bcdea0f099885276b31b24f7edf40f6cdbc0912672e22eee' \
      'matplotlib==3.8.4 --hash=sha256:cc4ccdc64e3039fc303defd119658148f2349239871db72cd74e2eeaa9b80b71' \
      'joblib==1.4.2 --hash=sha256:06d478d5674cbc267e7496a410ee875abd68e4340feff4490bcb7afb88060ae6' \
      'numba==0.59.1 --hash=sha256:dd2842fac03be4e5324ebbbd4d2d0c8c0fc6e0df75c09477dd45b288a0777389' \
      'tqdm==4.66.4 --hash=sha256:b75ca56b413b030bc3f00af51fd2c1a1a5eac6a0c1cca83cbb37a5c52abce644' \
      'networkx==3.3 --hash=sha256:28575580c6ebdaf4505b22c6256a2b9de86b316dc63ba9e93abde3d78dfdbcf2' \
      'statsmodels==0.14.2 --hash=sha256:4864a1c4615c5ea5f2e3b078a75bdedc90dd9da210a37e0738e064b419eccee2' \
      'seaborn==0.13.2 --hash=sha256:636f8336facf092165e27924f223d3c62ca560b1f2bb5dff7ab7fad265361987' \
      'Jinja2==3.1.6 --hash=sha256:85ece4451f492d0c13c5dd7c13a64681a86afae63a5f347908daf103ce6d2f67' \
      'scikit-learn==1.4.2 --hash=sha256:44c62f2b124848a28fd695db5bc4da019287abf390bfce602ddc8aa1ec186aae' \
      'plotly==5.22.0 --hash=sha256:68fc1901f098daeb233cc3dd44ec9dc31fb3ca4f4e53189344199c43496ed006' \
      'umap-learn==0.5.7 --hash=sha256:6a7e0be2facfa365a5ed6588447102bdbef32a0ef449535c25c97ea7e680073c' \
      'lazy_loader==0.4 --hash=sha256:342aa8e14d543a154047afb4ba8ef17f5563baad3fc610d7b15b213b0f119efc' \
      'dash==2.17.1 --hash=sha256:3eefc9ac67003f93a06bc3e500cae0a6787c48e6c81f6f61514239ae2da414e4' \
      'setuptools==75.8.0 --hash=sha256:e3982f444617239225d675215d51f6ba05f845d4eec313da4418fdbb56fb27e3' \
      'wheel==0.45.1 --hash=sha256:708e7481cc80179af0e556bbf0cc00b8444c7321e2700b8d8580231d13017248' \
      'contourpy==1.2.1 --hash=sha256:d4492d82b3bc7fbb7e3610747b159869468079fe149ec5c4d771fa1f614a14df' \
      'fonttools==4.53.0 --hash=sha256:fa1f3e34373aa16045484b4d9d352d4c6b5f9f77ac77a178252ccbc851e8b2ee' \
      'kiwisolver==1.4.5 --hash=sha256:040c1aebeda72197ef477a906782b5ab0d387642e93bda547336b8957c61022e' \
      'packaging==24.1 --hash=sha256:5b8f2217dbdbd2f7f384c41c628544e6d52f2d0f53c6d0c3ea61aa5d1d7ff124' \
      'patsy==0.5.6 --hash=sha256:19056886fd8fa71863fa32f0eb090267f21fb74be00f19f5c70b2e9d76c883c6' \
      'pillow==10.4.0 --hash=sha256:76a911dfe51a36041f2e756b00f96ed84677cdeb75d25c767f296c1c1eda1319' \
      'pynndescent==0.5.13 --hash=sha256:69aabb8f394bc631b6ac475a1c7f3994c54adf3f51cd63b2730fefba5771b949' \
      'pyparsing==3.1.2 --hash=sha256:f9db75911801ed778fe61bb643079ff86601aca99fcae6345aa67292038fb742' \
      'python-dateutil==2.9.0.post0 --hash=sha256:a8b2bc7bffae282281c8140a97d3aa9c14da0b136dfe83f850eea9a5f7470427' \
      'pytz==2024.1 --hash=sha256:328171f4e3623139da4983451950b28e95ac706e13f3f2630a879749e7a8b319' \
      'tenacity==8.5.0 --hash=sha256:b594c2a5945830c267ce6b79a166228323ed52718f30302c1359836112346687' \
      'threadpoolctl==3.5.0 --hash=sha256:56c1e26c150397e58c4926da8eeee87533b1e32bef131bd4bf6a2f45f3185467' \
      'typing_extensions==4.12.2 --hash=sha256:04e5ca0351e0f3f85c6853954072df659d0d13fac324d0072316b67d7794700d' \
      'tzdata==2024.1 --hash=sha256:9068bc196136463f5245e51efda838afa15aaeca9903f49050dfa2679db4d252' \
      'six==1.16.0 --hash=sha256:8abb2f1d86890a2dfb989f9a77cfcfd3e47c2a354b01111771326f8aa26e0254' \
      'dash-core-components==2.0.0 --hash=sha256:52b8e8cce13b18d0802ee3acbc5e888cb1248a04968f962d63d070400af2e346' \
      'dash-html-components==2.0.0 --hash=sha256:b42cc903713c9706af03b3f2548bda4be7307a7cf89b7d6eae3da872717d1b63' \
      'dash-table==5.0.0 --hash=sha256:19036fa352bb1c11baf38068ec62d172f0515f73ca3276c79dee49b95ddc16c9' \
      'cycler==0.12.1 --hash=sha256:85cef7cff222d8644161529808465972e51340599459b8ac3ccbac5a854e0d30' \
      'Flask==3.0.3 --hash=sha256:34e815dfaa43340d1d15a5c3a02b8476004037eb4840b34910c6e21679d288f3' \
      'llvmlite==0.42.0 --hash=sha256:c5bece0cdf77f22379f19b1959ccd7aee518afa4afbd3656c6365865f84903f9' \
      'MarkupSafe==3.0.4 --hash=sha256:6da83a088f8ef93b2d483a8232a4dbf4d69d3d8496b568a03c56becac43e1808' \
      'Werkzeug==3.0.6 --hash=sha256:1bc0c2310d2fbb07b1dd1105eba2f7af72f322e1e455f2f93c993bee8c8a5f17' \
      'importlib_metadata==10.2.0 --hash=sha256:c7a4bf1c7479601f6b8e437cfc14f4f77028ba62a8f34ae95cd93d9774dfba51' \
      'nest-asyncio==1.6.0 --hash=sha256:87af6efd6b5e897c81050477ef65c62e2b2f35d51703cae01aff2905b1852e1c' \
      'requests==2.34.2 --hash=sha256:2a0d60c172f83ac6ab31e4554906c0f3b3588d37b5cb939b1c061f4907e278e0' \
      'retrying==1.4.2 --hash=sha256:bbc004aeb542a74f3569aeddf42a2516efefcdaff90df0eb38fbfbf19f179f59' \
      'blinker==1.9.0 --hash=sha256:ba0efaa9080b619ff2f3459d1d500c57bddea4a6b424b60a91141db6fd2f08bc' \
      'certifi==2026.10.23 --hash=sha256:e9b54de76e530bb6cf0ccd036787103acb58fd42ba930ea8bf948ddbaa2f61d1' \
      'charset-normalizer==3.5.2 --hash=sha256:211d5a3eb6af8f513b8d4ca19a8c1b7accab1b5f0d3175f9826b03c1a920dc1f' \
      'click==8.5.1 --hash=sha256:8bb5376d2006950386f8c6427613334a2acadc5f559cb80e638d00b4df957e37' \
      'idna==3.20 --hash=sha256:ab7ae7122974553370f0bdb919e1a960b2cd1bc1ef0276416d896db81c14582c' \
      'itsdangerous==2.2.0 --hash=sha256:c6242fc49e35958c8b15141343aa660db5fc54d4f13a1db01a3f5891b98700ef' \
      'lazy-importer==0.1.0 --hash=sha256:bd93fab7bef18e842eea02b839410954d37889140dc64ca4d9680aec6880c739' \
      'urllib3==2.8.0 --hash=sha256:0cf3cae568d36aa9576b28dfb35f11328f1cb974ca7647d9475ebb86c75ac6e3' \
      'zipp==4.1.2 --hash=sha256:b30cb6cd253122169c47de245ca24a86bac2a5d3802ba15bf7ba6414eb9e144d' \
    | python -m pip install --no-cache-dir --only-binary=:all: --require-hashes -r /dev/stdin

# The tutorial recommends an editable installation. Keeping the public source
# tree also preserves native RNA-seq and FFLATT resources that a wheel may omit.
# Neither the user's local clone nor any downloaded paper enters this image.
RUN python - <<'PYTHON'
import hashlib
import io
import os
from pathlib import Path
import tarfile
import urllib.request

commit = os.environ["GENESNAKE_COMMIT"]
url = f"https://bitbucket.org/sonnhammergrni/genesnake/get/{commit}.tar.gz"
with urllib.request.urlopen(url, timeout=120) as response:
    archive = response.read()
actual = hashlib.sha256(archive).hexdigest()
if actual != os.environ["GENESNAKE_ARCHIVE_SHA256"]:
    raise RuntimeError(f"GeneSNAKE source checksum mismatch: {actual}")
with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as source:
    source.extractall("/opt", filter="data")
Path(f"/opt/sonnhammergrni-genesnake-{commit[:12]}").rename(os.environ["GENESNAKE_HOME"])
PYTHON
RUN python -m pip install --no-cache-dir --no-deps --no-build-isolation --editable "$GENESNAKE_HOME" \
    && python -m pip check \
    && python -c "import genesnake as gs; from pathlib import Path; import genesnake.data.noise_generators as noise; assert Path(noise.__file__).with_name('pc_genes_start_end_gc.txt').is_file(); assert callable(gs.GRNmodel.make_model); assert callable(gs.grn.make_FFLATTnetwork); assert callable(gs.grn.make_DAG); print('GeneSNAKE native installation and resources OK')"
# The core runs containers as the host UID. Import checks above create root-owned
# cache subdirectories; discard those and allow each runtime UID its own cache.
RUN rm -rf "$NUMBA_CACHE_DIR" "$MPLCONFIGDIR" \
    && install -d -m 1777 "$NUMBA_CACHE_DIR" "$MPLCONFIGDIR"

FROM upstream
WORKDIR /app
COPY wrappers/simulation_data_tools/simulators/genesnake/run_simulator.py /app/run_simulator.py
RUN chmod +x /app/run_simulator.py
ENTRYPOINT ["python", "/app/run_simulator.py", "--request", "/work/request/simulator-run-request.json", "--output-dir", "/work/out"]
