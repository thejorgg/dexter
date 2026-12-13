"""Weight-only int8 for Dexter-1: per-output-channel symmetric int8, dequantized to bf16 per call.

Halves the weight memory of the transformer linears (and optionally the token embedding)
at a small speed cost. Modules whose .weight the model reads directly stay as they are.
"""
import torch
import torch.nn.functional as F
from torch import nn

SKIP = ("pointer_head", "state_proj", "projection", "head_tokens")


GROUP = int(__import__("os").environ.get("DEXTER_INT8_GROUP", "128"))  # 0 = one scale per row


def _quantize_rows(w: torch.Tensor, group: int = 0) -> tuple[torch.Tensor, torch.Tensor]:
    w = w.detach().float()
    rows, cols = w.shape
    if group and cols % group == 0:
        g = w.view(rows, cols // group, group)
        scale = g.abs().amax(dim=2, keepdim=True).clamp(min=1e-8) / 127.0
        q = torch.round(g / scale).clamp(-127, 127).to(torch.int8).view(rows, cols)
        return q, scale.squeeze(2).to(torch.float16)
    scale = w.abs().amax(dim=1, keepdim=True).clamp(min=1e-8) / 127.0
    q = torch.round(w / scale).clamp(-127, 127).to(torch.int8)
    return q, scale.to(torch.float16)


def _dequant(q: torch.Tensor, scale: torch.Tensor) -> torch.Tensor:
    if scale.shape[-1] == 1:
        return q.to(torch.bfloat16) * scale.to(torch.bfloat16)
    rows, cols = q.shape[0], q.shape[-1]
    groups = scale.shape[-1]
    return (q.view(-1, groups, cols // groups).to(torch.bfloat16) * scale.to(torch.bfloat16).unsqueeze(-1)).view(*q.shape[:-1], cols)


class Int8Linear(nn.Module):
    def __init__(self, linear: nn.Linear):
        super().__init__()
        self.in_features, self.out_features = linear.in_features, linear.out_features
        q, scale = _quantize_rows(linear.weight, GROUP)
        self.register_buffer("qweight", q)
        self.register_buffer("scale", scale)
        self.bias = None if linear.bias is None else nn.Parameter(linear.bias.detach().to(torch.bfloat16), requires_grad=False)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        w = _dequant(self.qweight, self.scale)
        dtype = torch.bfloat16 if torch.is_autocast_enabled() else x.dtype
        b = None if self.bias is None else self.bias.to(dtype)
        return F.linear(x.to(dtype), w.to(dtype), b)


class Int8Embedding(nn.Module):
    def __init__(self, emb: nn.Embedding):
        super().__init__()
        self.num_embeddings, self.embedding_dim = emb.num_embeddings, emb.embedding_dim
        self.padding_idx = emb.padding_idx
        q, scale = _quantize_rows(emb.weight)
        self.register_buffer("qweight", q)
        self.register_buffer("scale", scale)
        self.out_dtype = emb.weight.dtype

    def forward(self, ids: torch.Tensor) -> torch.Tensor:
        return (self.qweight[ids].to(torch.bfloat16) * self.scale[ids].to(torch.bfloat16)).to(self.out_dtype)


def quantize_model(model: nn.Module, *, embeddings: bool = False) -> int:
    targets = []
    for name, mod in model.named_modules():
        if any(s in name for s in SKIP):
            continue
        if isinstance(mod, nn.Linear) and mod.weight.numel() >= 4096:
            targets.append((name, Int8Linear))
        elif embeddings and isinstance(mod, nn.Embedding) and name.endswith("embed_tokens"):
            targets.append((name, Int8Embedding))
    for name, cls in targets:
        parent_name, _, child = name.rpartition(".")
        parent = model.get_submodule(parent_name) if parent_name else model
        old = getattr(parent, child)
        setattr(parent, child, cls(old))
        del old
    torch.cuda.empty_cache()
    return len(targets)
