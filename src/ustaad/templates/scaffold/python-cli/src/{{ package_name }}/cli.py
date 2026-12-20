import argparse


def main() -> None:
    parser = argparse.ArgumentParser(description="{{ description }}")
    parser.add_argument("--version", action="version", version="0.1.0")
    parser.parse_args()


if __name__ == "__main__":
    main()
