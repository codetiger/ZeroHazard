"""ZeroHazard benchmark registry.

One entry per benchmark program. Fields:
  name     unique id, "<suite>.<program>"
  suite    coremark | dhrystone | embench | tacle | polybench | riscv-tests | mibench
  family   algorithm family. Copies of the same algorithm in different suites
           share a family, and a family is never split between train and
           held-out (so "held-out" really is unseen code).
  srcs     C sources (absolute paths)
  incs     include dirs
  defs     extra -D flags
  libs     extra link libraries
  argv     arguments passed to main() (MiBench)
  files    {virtual name: (source path, max bytes)} embedded input files (fopen)
  patches  [(file basename, old text, new text)] exact substitutions applied to
           a private copy of the sources (each is a recorded deviation)
  hooks    "exit": route exit() back to the harness
  notes    deviations from the original benchmark
"""
import glob
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "flow"))
from hazard3 import H3  # noqa: E402

TP = os.path.join(ROOT, "third_party")
H3SIM = os.path.join(H3, "test", "sim")
BENCH = os.path.join(ROOT, "sw", "bench")
TACLE = os.path.join(TP, "bench", "tacle-bench", "bench")
POLY = os.path.join(TP, "bench", "polybench")
MIB = os.path.join(TP, "bench", "mibench")
EMB = os.path.join(H3SIM, "embench", "embench-iot")
RVT = os.path.join(H3SIM, "riscv-tests", "riscv-tests", "benchmarks")
CM = os.path.join(H3SIM, "coremark", "dist")


def B(name, suite, family, srcs, incs=(), defs=(), libs=("-lm",), argv=(), files=None,
      patches=(), hooks=(), notes=""):
    return dict(name=name, suite=suite, family=family, srcs=list(srcs), incs=list(incs),
                defs=list(defs), libs=list(libs), argv=list(argv), files=files or {},
                patches=list(patches), hooks=list(hooks), notes=notes)


# Algorithm families shared across suites (see module docstring).
FAMILY = {
    # Embench
    "embench.cubic": "basicmath", "embench.minver": "minver", "embench.st": "st",
    "embench.statemate": "statemate", "embench.md5sum": "md5", "embench.crc32": "crc32",
    "embench.nettle-aes": "aes", "embench.huffbench": "huffman", "embench.ud": "lu",
    "embench.edn": "dsp-filter", "embench.picojpeg": "jpeg", "embench.primecount": "prime",
    "embench.matmult-int": "matmul",
    # TACLeBench
    "tacle.cubic": "basicmath", "tacle.deg2rad": "basicmath", "tacle.rad2deg": "basicmath",
    "tacle.isqrt": "basicmath", "tacle.minver": "minver", "tacle.st": "st",
    "tacle.statemate": "statemate", "tacle.md5": "md5", "tacle.sha": "sha1",
    "tacle.bitcount": "bitcount", "tacle.fft": "fft", "tacle.rijndael_dec": "aes",
    "tacle.rijndael_enc": "aes", "tacle.huff_dec": "huffman", "tacle.huff_enc": "huffman",
    "tacle.ludcmp": "lu", "tacle.fir2dim": "dsp-filter", "tacle.iir": "dsp-filter",
    "tacle.lms": "dsp-filter", "tacle.filterbank": "dsp-filter", "tacle.jfdctint": "jpeg",
    "tacle.cjpeg_transupp": "jpeg", "tacle.cjpeg_wrbmp": "jpeg", "tacle.prime": "prime",
    "tacle.matrix1": "matmul", "tacle.quicksort": "quicksort", "tacle.adpcm_dec": "adpcm",
    "tacle.adpcm_enc": "adpcm", "tacle.gsm_dec": "gsm", "tacle.gsm_enc": "gsm",
    # PolyBench
    "polybench.gemm": "matmul", "polybench.2mm": "matmul", "polybench.3mm": "matmul",
    "polybench.lu": "lu", "polybench.ludcmp": "lu",
    "polybench.symm": "matmul", "polybench.syr2k": "matmul", "polybench.syrk": "matmul",
    "polybench.trmm": "matmul", "polybench.doitgen": "matmul",
    "polybench.atax": "blas2", "polybench.bicg": "blas2", "polybench.mvt": "blas2",
    "polybench.gemver": "blas2", "polybench.gesummv": "blas2",
    "polybench.jacobi-1d": "stencil", "polybench.jacobi-2d": "stencil", "polybench.seidel-2d": "stencil",
    "polybench.heat-3d": "stencil", "polybench.fdtd-2d": "stencil", "polybench.adi": "stencil",
    "polybench.durbin": "tri-solve", "polybench.trisolv": "tri-solve",
    # riscv-tests
    "riscv-tests.qsort": "quicksort",
    # MiBench
    "mibench.basicmath": "basicmath", "mibench.bitcount": "bitcount", "mibench.qsort": "quicksort",
    "mibench.crc32": "crc32", "mibench.fft": "fft", "mibench.sha": "sha1",
}


def fam(name):
    return FAMILY.get(name, name.split(".", 1)[1])


# PolyBench kernels built on sqrt/exp/pow: no meaningful integer version.
POLY_FLOAT_ONLY = {"correlation", "cholesky", "gramschmidt", "deriche"}

# Programs left out, with the reason (reported by `zh_bench.py list --excluded`).
EXCLUDED = {
    "polybench.correlation": "needs sqrt; no integer version",
    "polybench.cholesky": "needs sqrt; no integer version",
    "polybench.gramschmidt": "needs sqrt; no integer version",
    "polybench.deriche": "needs exp/pow; no integer version",
    "mibench.patricia": "needs BSD sockets headers (inet_aton etc.)",
    "tacle.quicksort": "image+bss > 64 KiB RAM",
    "tacle.mpeg2": "image+bss > 64 KiB RAM",
    "tacle.susan": "image+bss > 64 KiB RAM",
}


def cfiles(d):
    return sorted(glob.glob(os.path.join(d, "*.c")))


def all_benchmarks():
    out = []

    # ---- CoreMark (Hazard3 barebones port; harness hooked into start/stop_time)
    out.append(B("coremark.coremark", "coremark", "coremark",
                 [os.path.join(CM, f) for f in ("core_list_join.c", "core_main.c", "core_matrix.c",
                                                "core_state.c", "core_util.c")]
                 + [os.path.join(BENCH, "coremark", "core_portme.c"),
                    os.path.join(CM, "barebones", "ee_printf.c"), os.path.join(CM, "barebones", "cvt.c")],
                 incs=[CM, os.path.join(CM, "barebones")],
                 defs=["ITERATIONS=10", "PERFORMANCE_RUN=1", 'FLAGS_STR="\\"-O2\\""'],
                 patches=[("core_main.c", "    total_errors += check_data_types();\n",
                             "    total_errors += check_data_types();\n    int zh_errors = total_errors;\n"),
                            ("core_main.c", "    portable_fini(&(results[0].port));\n\n    return MAIN_RETURN_VAL;",
                             "    portable_fini(&(results[0].port));\n\n    return zh_errors;")],
                 notes="10 iterations (10 s rule not applied); returns CRC/data-type error count (not the 10 s check); "
                       "prints to UART directly, outside the hash"))

    # ---- Dhrystone 2.2 (Hazard3's copy)
    d = os.path.join(BENCH, "dhrystone")
    out.append(B("dhrystone.dhrystone", "dhrystone", "dhrystone",
                 [os.path.join(d, f) for f in ("dhrystone.c", "dhrystone_main.c", "util.c")],
                 incs=[d], defs=["NUMBER_OF_RUNS=2000"],
                 notes="2000 runs; not self-checking, verified by output hash against rvcpp"))

    # ---- Embench-IoT (22 programs, Hazard3's submodule)
    for p in sorted(os.listdir(os.path.join(EMB, "src"))):
        srcs = cfiles(os.path.join(EMB, "src", p)) + [
            os.path.join(EMB, "support", "main.c"), os.path.join(EMB, "support", "beebsc.c"),
            os.path.join(BENCH, "embench", "boardsupport.c")]
        n = f"embench.{p}"
        out.append(B(n, "embench", fam(n), srcs,
                     incs=[os.path.join(EMB, "support"), os.path.join(BENCH, "embench"),
                           os.path.join(EMB, "src", p)],
                     defs=["CPU_MHZ=1", "WARMUP_HEAT=0"]))

    # ---- TACLeBench (kernel, sequential, app)
    for cat in ("kernel", "sequential", "app"):
        for p in sorted(os.listdir(os.path.join(TACLE, cat))):
            d = os.path.join(TACLE, cat, p)
            if not os.path.isdir(d):
                continue
            n = f"tacle.{p}"
            if n in EXCLUDED:
                continue
            out.append(B(n, "tacle", fam(n), cfiles(d), incs=[d]))

    # ---- PolyBench/C 4.2.1: MINI dataset, int data type, arrays dumped to hash
    with open(os.path.join(POLY, "utilities", "benchmark_list")) as f:
        for rel in f.read().split():
            src = os.path.normpath(os.path.join(POLY, rel))
            p = os.path.splitext(os.path.basename(src))[0]
            if p in POLY_FLOAT_ONLY:
                continue
            n = f"polybench.{p}"
            out.append(B(n, "polybench", fam(n),
                         [src, os.path.join(POLY, "utilities", "polybench.c")],
                         incs=[os.path.join(POLY, "utilities"), os.path.dirname(src)],
                         defs=["MINI_DATASET", "DATA_TYPE_IS_INT", "POLYBENCH_DUMP_ARRAYS",
                               "POLYBENCH_STACK_ARRAYS", "SCALAR_VAL(x)=((int)(x))"],
                         patches=[("polybench.h",
                                   "# define polybench_start_instruments\n"
                                   "# define polybench_stop_instruments\n",
                                   "# include \"zhb.h\"\n"
                                   "# define polybench_start_instruments zhb_start();\n"
                                   "# define polybench_stop_instruments zhb_stop();\n")],
                         notes="MINI dataset, int data type, stack arrays; output arrays verified by hash"))

    # ---- riscv-tests benchmarks (single-thread, scalar)
    for p in ("median", "memcpy", "multiply", "qsort", "rsort", "spmv", "towers", "vvadd"):
        d = os.path.join(RVT, p)
        n = f"riscv-tests.{p}"
        out.append(B(n, "riscv-tests", fam(n), cfiles(d), incs=[d, os.path.join(RVT, "common"), os.path.join(RVT, "..", "env")]))

    # ---- MiBench (bare-metal ports with embedded, truncated inputs)
    m = MIB
    out += [
        B("mibench.basicmath", "mibench", "basicmath",
          [os.path.join(m, "automotive/basicmath", f) for f in
           ("basicmath_small.c", "rad2deg.c", "cubic.c", "isqrt.c")],
          incs=[os.path.join(m, "automotive/basicmath")], hooks=["exit"],
          libs=["-lm", "-u", "_printf_float"],
          patches=[("basicmath_small.c", "for(a1=1;a1<10;a1++)", "for(a1=1;a1<2;a1++)"),
                   ("basicmath_small.c", "for(b1=10;b1>0;b1--)", "for(b1=10;b1>8;b1--)")],
          notes="cubic sweep cut from 18000 to 400 solves (a1 1..1, b1 10..9)"),
        B("mibench.bitcount", "mibench", "bitcount",
          [os.path.join(m, "automotive/bitcount", f) for f in
           ("bitcnt_1.c", "bitcnt_2.c", "bitcnt_3.c", "bitcnt_4.c", "bitcnts.c", "bitfiles.c",
            "bitstrng.c", "bstr_i.c")],
          incs=[os.path.join(m, "automotive/bitcount")], argv=["10000"], hooks=["exit"],
          libs=["-lm", "-u", "_printf_float"],
          patches=[("bitcnts.c", "int i, cminix, cmaxix;", "int i, cminix = 0, cmaxix = 0;")],
          notes="10000 iterations (small run uses 75000); uninitialised cminix/cmaxix zeroed "
                "(UB in original, reached because clock() is constant)"),
        B("mibench.qsort", "mibench", "quicksort",
          [os.path.join(m, "automotive/qsort", "qsort_small.c")],
          argv=["input_small.dat"], files={"input_small.dat": (os.path.join(m, "automotive/qsort/input_small.dat"), 6000)},
          patches=[("qsort_small.c", "#define MAXARRAY 60000", "#define MAXARRAY 600"),
                   ("qsort_small.c", "char qstring[128];", "char qstring[32];")],
          hooks=["exit"], notes="input truncated to 6000 bytes; MAXARRAY 600, 32-byte strings"),
        B("mibench.stringsearch", "mibench", "stringsearch",
          [os.path.join(m, "office/stringsearch", f) for f in
           ("bmhasrch.c", "bmhisrch.c", "bmhsrch.c", "pbmsrch_small.c")],
          incs=[os.path.join(m, "office/stringsearch")], hooks=["exit"], notes="small input, unchanged"),
        B("mibench.crc32", "mibench", "crc32",
          [os.path.join(m, "telecomm/CRC32", "crc_32.c")], incs=[os.path.join(m, "telecomm/CRC32")],
          argv=["small.pcm"], files={"small.pcm": (os.path.join(m, "telecomm/adpcm/data/small.pcm"), 16384)},
          hooks=["exit"], notes="input: first 16 KiB of adpcm small.pcm"),
        B("mibench.fft", "mibench", "fft",
          [os.path.join(m, "telecomm/FFT", f) for f in ("main.c", "fftmisc.c", "fourierf.c")],
          incs=[os.path.join(m, "telecomm/FFT")], argv=["4", "512"], hooks=["exit"],
          libs=["-lm", "-u", "_printf_float"],
          notes="4 waves, 512 points (small run uses 4096)"),
        B("mibench.sha", "mibench", "sha1",
          [os.path.join(m, "security/sha", f) for f in ("sha_driver.c", "sha.c")],
          incs=[os.path.join(m, "security/sha")], argv=["input_small.asc"],
          files={"input_small.asc": (os.path.join(m, "security/sha/input_small.asc"), 16384)},
          hooks=["exit"], notes="input truncated to 16 KiB"),
        B("mibench.blowfish", "mibench", "blowfish",
          [os.path.join(m, "security/blowfish", f) for f in
           ("bf.c", "bf_skey.c", "bf_ecb.c", "bf_enc.c", "bf_cbc.c", "bf_cfb64.c", "bf_ofb64.c")],
          incs=[os.path.join(m, "security/blowfish")],
          argv=["e", "input_small.asc", "output_small.enc", "1234567890abcdeffedcba0987654321"],
          files={"input_small.asc": (os.path.join(m, "security/blowfish/input_small.asc"), 8192)},
          patches=[("bf.c", "unsigned char indata[40],outdata[40],ivec[8];",
                    "unsigned char indata[40],outdata[40],ivec[8] = {0};"),
                   ("bf.c", "\tint num;", "\tint num = 0;")],
          hooks=["exit"], notes="encrypt only, input truncated to 8 KiB; output file hashed; "
                                "uninitialised ivec/num zeroed (UB in original)"),
    ]

    names = [b["name"] for b in out]
    assert len(names) == len(set(names)), "duplicate benchmark names"
    return out


if __name__ == "__main__":
    bs = all_benchmarks()
    from collections import Counter
    print(len(bs), dict(Counter(b["suite"] for b in bs)))
