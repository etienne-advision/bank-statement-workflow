"""Worker entrypoint: discover the project's workflows and run the worker.

The managed deployment injects MISTRAL_SA_TOKEN_PATH, SERVER_URL and
DEPLOYMENT_NAME; the SDK picks authentication up on its own.
"""
import asyncio

import mistralai.workflows as workflows


async def main() -> None:
    workflow_classes = workflows.discover_all_workflows_in_package("worker.workflows")
    await workflows.run_worker(workflow_classes)


if __name__ == "__main__":
    asyncio.run(main())
