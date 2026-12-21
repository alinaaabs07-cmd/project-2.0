.PHONY: run test clean
run:
	python3 src/main.py --config config.ini

test:
	python3 -m unittest discover -s tests -v

clean:
	rm -rf output __pycache__ src/__pycache__ tests/__pycache__
