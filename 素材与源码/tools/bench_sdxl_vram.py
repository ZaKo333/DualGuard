"""量一下 SDXL-turbo 在这台 8 GB 卡上的三种显存策略，挑最快的出图配置。

三种：① 全量驻留（会溢出到共享内存）② model cpu offload ③ 只留 unet+vae、文本编码器挪 CPU。
只跑 3 张/策略，够判断数量级。
"""
from __future__ import annotations

import pathlib
import time

import numpy as np
import torch

WS = pathlib.Path(__file__).resolve().parents[2]
MODEL = WS / "_对话与产物" / "模型" / "sdxl-turbo"
PROMPT = ("close-up portrait photo of a Chinese woman, 30 years old, natural window light, "
          "sharp focus, detailed skin texture, 50mm lens")


def bench(tag: str, pipe, n: int = 3, size: int = 768, **kw) -> None:
    ts = []
    for i in range(n):
        t = time.time()
        call = dict(num_inference_steps=2, guidance_scale=0.0, width=size, height=size,
                    generator=torch.Generator("cuda").manual_seed(i + 1), **kw)
        if "prompt_embeds" not in call:      # 二者只能给一个
            call["prompt"] = PROMPT
        img = pipe(**call).images[0]
        ts.append(time.time() - t)
        assert np.array(img).std() > 1
    print(f"[{tag}] {size}px  {['%.1f' % x for x in ts]}  "
          f"中位 {sorted(ts)[len(ts) // 2]:.1f}s", flush=True)


def main() -> int:
    from diffusers import AutoPipelineForText2Image

    pipe = AutoPipelineForText2Image.from_pretrained(
        str(MODEL), torch_dtype=torch.float16, variant="fp16", use_safetensors=True)
    pipe.set_progress_bar_config(disable=True)
    pipe.to("cuda")
    pipe.unet.to(memory_format=torch.channels_last)
    pipe.vae.enable_slicing()

    # ③ 先把 6 个 prompt 的 embedding 算好（这一步用 GPU 上的文本编码器），再把 TE 挪走
    t = time.time()
    emb = pipe.encode_prompt(PROMPT, device=torch.device("cuda"),
                             num_images_per_prompt=1, do_classifier_free_guidance=False)
    # XL 的 encode_prompt 返回 (prompt_embeds, negative_prompt_embeds,
    #                                pooled_prompt_embeds, negative_pooled_prompt_embeds)
    print(f"  encode_prompt 返回 {len(emb)} 项", flush=True)
    pipe.text_encoder.to("cpu")
    pipe.text_encoder_2.to("cpu")
    torch.cuda.empty_cache()
    print(f"  显存占用 {torch.cuda.memory_allocated()/2**20:.0f} MB", flush=True)
    bench("unet驻留+TE在CPU", pipe, prompt_embeds=emb[0], pooled_prompt_embeds=emb[2])

    pipe.text_encoder.to("cuda")
    pipe.text_encoder_2.to("cuda")
    bench("全量驻留", pipe)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
