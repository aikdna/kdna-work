# Report Utility (Sample Project)

A small local reporting helper used by Example 1 to demonstrate multi-step autonomous workspace auditing without mounting any `.kdna` file.

## Configuration

Set `STRICT_MODE=1` in the environment to reject missing optional fields during configuration loading.

## Modules

- `src/config.py`: Reads runtime configuration flags.
- `src/loader.py`: Loads local report files inside `base_dir` and summarizes numeric score lists.
