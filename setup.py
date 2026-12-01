from pathlib import Path

from setuptools import find_packages, setup


def find_version() -> str:
    version = "0.0.1"
    extension_yaml_path = Path(__file__).parent / "extension" / "extension.yaml"
    try:
        with open(extension_yaml_path, encoding="utf-8") as f:
            for line in f:
                if line.startswith("version"):
                    version = line.split(" ")[-1].strip().strip('"')
                    break
    except Exception:
        pass
    return version


setup(
    name="solarwinds_orion",
    version=find_version(),
    description="Dynatrace Extensions 2.0 extension that polls the SolarWinds Platform (Orion) via SWIS",
    packages=find_packages(exclude=["tests", "tests.*"]),
    python_requires=">=3.10",
    include_package_data=True,
    install_requires=["dt-extensions-sdk", "requests>=2.28"],
    extras_require={"dev": ["dt-extensions-sdk[cli]", "pytest", "ruff"]},
)
