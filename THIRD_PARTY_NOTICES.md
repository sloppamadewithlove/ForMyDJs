# Third-Party Notices

ForMyDJ source code in this repository is licensed under the [MIT License](LICENSE).

When Audio-DLSS 24-bit neural high-band restoration runs on compressed audio (auto-enabled by default for WAV/AIFF exports), ForMyDJ downloads unmodified pretrained model weights directly from Hugging Face into the user's local application cache (`~/Library/Application Support/ForMyDJ/models/`) and verifies their SHA-256 cryptographic digests before loading with `weights_only=True`. No third-party model weights are stored inside this repository.

## Pretrained Audio Restoration Checkpoints (Downloaded On Demand)

1. **Apollo (`JusperLee/Apollo` — `pytorch_model.bin`)**
   - **Authors:** Kai Li and Yi Luo (*"Apollo: Band-sequence Modeling for High-Quality Audio Restoration"*, `arXiv:2409.08514`)
   - **Source:** https://huggingface.co/JusperLee/Apollo (`SHA-256: 99d9af7f1ff20e63c393035513a655392818d66b4d7fc23d658175c1f15e8d76`)
   - **License:** Creative Commons Attribution-ShareAlike 4.0 International ([CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/))
   - **Usage in ForMyDJ:** Used unmodified at runtime on Apple Metal (`MPS`) and NVIDIA (`CUDA`) devices to predict missing high-frequency music sub-bands above detected lossy codec cutoffs. Commercial and DJ use is permitted under CC BY-SA 4.0; any redistribution of modified weights must retain CC BY-SA 4.0 attribution.

2. **MPASCNet (`Xinghour/MPASCNet` — `best`)**
   - **Authors:** Xinghour et al.
   - **Source:** https://huggingface.co/Xinghour/MPASCNet (`SHA-256: 641ba891ca4cfb4589e932b174b73569d2d78ead3d5e750f3f9d5eb6d416bc19`)
   - **License:** Upstream code under [Apache-2.0](https://www.apache.org/licenses/LICENSE-2.0); official music checkpoint under Creative Commons Attribution 4.0 International ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/))
   - **Usage in ForMyDJ:** Used unmodified at runtime as a lightweight CPU fallback when GPU acceleration (`MPS` / `CUDA`) is unavailable.
