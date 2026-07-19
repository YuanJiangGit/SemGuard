.PHONY: check smoke docker model-check redcode

check:
	python3 scripts/maintenance/check_repository.py
	python3 -m compileall -q -x 'third_party|artifacts|outputs' .

smoke:
	cd plugins/semguard && npm run smoke

model-check:
	bash scripts/maintenance/verify_model_rebuild.sh

redcode:
	bash scripts/setup/fetch_redcode.sh

docker:
	bash scripts/setup/build_redcode_image.sh
