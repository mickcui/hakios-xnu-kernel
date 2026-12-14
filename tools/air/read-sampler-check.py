#!/usr/bin/env python3
"""Compare integer texture reads on softpipe and compile both AIR forms for A630."""
import os
from pathlib import Path
import re
import runpy
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
TEX = runpy.run_path(str(HERE / "texopcheck.py"))
BUILD = HERE.parents[1] / "build/mesa-host/build/src"
TOOLS = BUILD / "gallium/drivers/freedreno"
AIR = BUILD / "compiler/air/air2nir"
ENV = dict(os.environ, AIR_RUN_SOFTWARE="1", MESA_SHADER_CACHE_DISABLE="true")


def shader(width, x, y, level, *, modern=True, error=None):
    ty = f"i{width}"
    xy = f"<2 x {ty}>"
    name = "air.read_texture_2d." + ("i16." if width == 16 else "") + "v4f32"
    ret = "{ <4 x float>, i8 }"
    args = [("ptr addrspace(1)", "%t")]
    decl = body = ""
    if modern:
        param = "i32 1" if error == "getter" else ""
        decl = "declare ptr addrspace(2) @air.get_read_sampler(" + ("i32" if param else "") + ")\n"
        body = f"  %marker = call ptr addrspace(2) @air.get_read_sampler({param})\n"
        args.append(("ptr addrspace(2)", "%s" if error == "ordinary" else "%marker"))
    args.append((xy, f"<{ty} {x}, {ty} {y}>"))
    if modern:
        args.append((xy, f"<{ty} 1, {ty} 0>" if error == "offset" else "zeroinitializer"))
    args.append(("i16" if error == "width" else ty, str(level)))
    if error != "missing":
        args.append(("i32", "2" if error == "flags" else "0"))
    decl += f"declare {ret} @{name}(" + ", ".join(t for t, _ in args) + ")"
    body += f"  %r = call {ret} @{name}(" + ", ".join(f"{t} {v}" for t, v in args) + ")\n"
    body += f"  %v = extractvalue {ret} %r, 0"
    return TEX["build"](decl, body, error == "ordinary", "2d<float, access::read>", "air.read")


def run(*args, source=None):
    return subprocess.run(args, input=source, text=True, capture_output=True,
                          check=True, timeout=30, env=ENV).stdout


def check(directory):
    bc = directory / "fetch.bc"
    total = 0
    for modern in (False, True):
        for width in (16, 32):
            for x, y, level in ((0, 0, 0), (2, 3, 0), (3, 1, 0), (0, 0, 3), (0, 0, 6)):
                source = shader(width, x, y, level, modern=modern)
                run("llvm-as", "-o", bc, "-", source=source)
                result = run(TOOLS / "ir3_compiler", "--chip-id", "0x06030001", bc)
                if not re.search(r"FRAG prog .*: [1-9]\d* instr,", result):
                    raise ValueError("missing ir3 output")
                mip = ["--miplevels", "B8G8R8A8_UNORM"] if level else []
                text = run(TOOLS / "air_run", *mip, bc)
                expected = ([(level + 1) >> i & 1 for i in range(4)] if mip else TEX["texel"](x, y))
                got = [float(v) for v in text.split("came back as:\n")[1].splitlines()[:4]]
                print(f"modern={modern} width={width} xy={x},{y} mip={level} result={got}")
                if "read back from softpipe (software)" not in text or got != expected:
                    raise ValueError(f"expected {expected}, got {text}")
                total += 1

    refused = {"getter": "invalid air.get_read_sampler signature",
               "ordinary": "expected air.get_read_sampler()",
               "offset": "requires a matching zero vector",
               "width": "unexpected 2D read sampler signature",
               "flags": "unexpected 2D read sampler signature",
               "missing": "unexpected read sampler argument count"}
    for error, reason in refused.items():
        run("llvm-as", "-o", bc, "-", source=shader(32, 1, 2, 0, error=error))
        result = run(AIR, "--report", bc)
        if reason not in result or "translate=fail" not in result or "crash=" in result:
            raise ValueError(f"unexpected rejection for {error}: {result}")
        print(f"{error}: rejected ({reason})")
    print(f"{total} pixel comparisons and ir3 compilations, {len(refused)} rejected cases")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(tmp))
