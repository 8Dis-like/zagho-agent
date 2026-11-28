.PHONY: test demo

test:
	python3 -m unittest discover -s tests -v

demo:
	python3 -m habit_agent init
	python3 -m habit_agent log "25m An example article https://example.com #reading on MacBook"
	python3 -m habit_agent digest
