FROM ghcr.io/home-assistant/home-assistant:2026.12.0

# Pre-install the integration's requirements so Home Assistant does not have to
# install them on first start. Fails the build if installation fails.
COPY custom_components/wiser_by_feller/manifest.json /tmp/manifest.json

RUN python3 -c "import json,subprocess,sys; reqs=json.load(open('/tmp/manifest.json')).get('requirements',[]); reqs and subprocess.run([sys.executable,'-m','uv','pip','install','--quiet','--index-strategy','unsafe-first-match',*reqs],check=True)"
