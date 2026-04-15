import os
from pathlib import Path

from setuptools import find_packages, setup


ROOT = Path(__file__).parent
PACKAGE_VERSION = os.environ.get("PACKAGE_VERSION", "0.1.0.dev0")


setup(
    name="commit-log",
    version=PACKAGE_VERSION,
    description="Interactive CLI for generating developer time logs from git commits",
    long_description=(ROOT / "README.md").read_text(encoding="utf-8"),
    long_description_content_type="text/markdown",
    author="OpenAI Codex",
    author_email="support@openai.com",
    license="MIT",
    url="https://github.com/ssenthilnathan3/commit-log",
    python_requires=">=3.10",
    packages=find_packages(include=["commit_log", "commit_log.*"]),
    include_package_data=True,
    install_requires=["cryptography>=44"],
    entry_points={
        "console_scripts": [
            "commit-log=commit_log.cli:main",
        ]
    },
    keywords=["cli", "git", "time-tracking", "frappe", "developer-tools"],
    classifiers=[
        "Development Status :: 3 - Alpha",
        "Environment :: Console",
        "Intended Audience :: Developers",
        "License :: OSI Approved :: MIT License",
        "Programming Language :: Python :: 3",
        "Programming Language :: Python :: 3.10",
        "Programming Language :: Python :: 3.11",
        "Topic :: Software Development :: Version Control :: Git",
        "Topic :: Utilities",
    ],
)
