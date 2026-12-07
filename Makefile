.PHONY: dev test seed reset

dev:
	docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build

test:
	cd backend && ./venv/bin/python -m pytest -q
	cd frontend && npm run build && npm test

seed:
	cd backend && python -m scripts.seed_demo

reset:
	docker compose down -v
