import json
import os
from pathlib import Path

import gradio_app
import torch
from safetensors.torch import load_file
from torch import nn


class Snake(nn.Module):
    def __init__(self, channels):
        super().__init__()
        self.alpha = nn.Parameter(torch.ones(1, channels, 1))

    def forward(self, x):
        return x + (self.alpha + 1e-9).reciprocal() * torch.sin(self.alpha * x).square()


class Residual(nn.Module):
    def __init__(self, channels, dilation):
        super().__init__()
        self.layers = nn.Sequential(
            Snake(channels),
            nn.Conv1d(channels, channels, 7, padding=3 * dilation, dilation=dilation),
            Snake(channels),
            nn.Conv1d(channels, channels, 1),
        )

    def forward(self, x):
        return x + self.layers(x)


class DistilledDecoder(nn.Module):
    def __init__(self, width, sample_rate):
        super().__init__()
        if sample_rate != 48000:
            raise ValueError("Irodori-TTS requires a 48 kHz decoder")
        self.projection = nn.Conv1d(32, 1024, 1)
        self.intro = nn.Conv1d(1024, width, 7, padding=3)
        self.blocks = nn.ModuleList()
        for i, stride in enumerate((12, 10, 8, 2)):
            before, after = width // 2**i, width // 2 ** (i + 1)
            self.blocks.append(
                nn.Sequential(
                    Snake(before),
                    nn.ConvTranspose1d(
                        before, after, 2 * stride, stride=stride, padding=stride // 2
                    ),
                    *(Residual(after, dilation) for dilation in (1, 3, 9)),
                )
            )
        last = width // 16
        self.post = nn.Sequential(Snake(last), nn.Conv1d(last, 1, 7, padding=3), nn.Tanh())

    def forward(self, latent):
        x = self.intro(self.projection(latent))
        for block in self.blocks:
            x = block(x)
        return self.post(x)


build_model_section = gradio_app._build_model_section
load_runtime = gradio_app.load_runtime


def build_model_section_cpu_codec(controls, widgets, *, checkpoint):
    build_model_section(controls, widgets, checkpoint=checkpoint)
    controls["codec_device"].value = "cpu"


def load_runtime_distilled_decoder(values):
    runtime, loaded_now = load_runtime(values)
    if not getattr(runtime, "_distilled_decoder_loaded", False):
        directory = Path(os.environ["IRODORI_DISTILLED_DECODER_DIR"])
        config = json.loads((directory / "config.json").read_text())
        decoder = DistilledDecoder(**config)
        decoder.load_state_dict(load_file(str(directory / "model.safetensors")))
        decoder.eval().requires_grad_(False)
        decoder.to(runtime.codec.device, runtime.codec.dtype)
        runtime.codec.model.quantizer.out_proj = nn.Identity()
        runtime.codec.model.decoder = decoder
        runtime._distilled_decoder_loaded = True
    return runtime, loaded_now


gradio_app._build_model_section = build_model_section_cpu_codec
gradio_app.load_runtime = load_runtime_distilled_decoder

gradio_app.main()
