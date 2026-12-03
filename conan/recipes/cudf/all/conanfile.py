# Copyright (c) ByteDance Ltd. and/or its affiliates.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import os

from conan import ConanFile
from conan.errors import ConanInvalidConfiguration
from conan.tools.build import build_jobs
from conan.tools.cmake import CMake, CMakeDeps, CMakeToolchain, cmake_layout
from conan.tools.files import copy, get, replace_in_file

required_conan_version = ">=2.0"


class CudfConan(ConanFile):
    """libcudf built from source with its own CMake build.

    libcudf's build fetches RMM, rapids-logger, KvikIO, CCCL, cuCollections, nvCOMP and its other
    dependencies with rapids-cmake at configure time, so building this package needs network
    access and a CUDA 12 toolkit (nvcc on PATH or CUDACXX set). Consumers find it with
    find_package(cudf CONFIG) through the CMake configs that libcudf installs.
    """

    name = "cudf"
    description = "GPU DataFrame library"
    license = "Apache-2.0"
    url = "https://github.com/bytedance/bolt"
    homepage = "https://github.com/rapidsai/cudf"
    package_type = "shared-library"
    settings = "os", "arch", "compiler", "build_type"
    options = {
        # Value of CMAKE_CUDA_ARCHITECTURES: "RAPIDS" (all architectures RAPIDS releases support),
        # "NATIVE" (the GPUs on the build machine) or a list such as "80-real;90".
        "cuda_architectures": ["ANY"],
    }
    default_options = {
        "cuda_architectures": "RAPIDS",
    }

    def requirements(self):
        self.requires("zlib/[>=1.3.1 <2]")

    def validate(self):
        if self.settings.os != "Linux":
            raise ConanInvalidConfiguration(f"{self.ref} is only supported on Linux")
        if self.settings.compiler != "gcc":
            raise ConanInvalidConfiguration(f"{self.ref} requires gcc as the CUDA host compiler")
        if self.settings.compiler.get_safe("libcxx") != "libstdc++11":
            raise ConanInvalidConfiguration(f"{self.ref} requires compiler.libcxx=libstdc++11")

    def package_id(self):
        # libcudf builds as C++17 regardless of the consumer's standard.
        del self.info.settings.compiler.cppstd

    def layout(self):
        cmake_layout(self, src_folder="src")

    def source(self):
        get(self, **self.conan_data["sources"][self.version], strip_root=True)
        # libcudf treats host compiler warnings as errors, which breaks on newer gcc releases.
        configure_cuda = os.path.join(self.source_folder, "cpp", "cmake", "Modules", "ConfigureCUDA.cmake")
        replace_in_file(self, configure_cuda, "-Wall -Werror -Wno-unknown-pragmas", "-Wall -Wno-unknown-pragmas")
        replace_in_file(self, configure_cuda, "-Xcompiler=-Wall,-Werror,", "-Xcompiler=-Wall,")

    def generate(self):
        tc = CMakeToolchain(self)
        # The cppstd block would also set CMAKE_CUDA_STANDARD; nvcc has no C++23 dialect.
        tc.blocks.remove("cppstd")
        tc.cache_variables["CMAKE_CUDA_ARCHITECTURES"] = str(self.options.cuda_architectures)
        cxx = self.conf.get("tools.build:compiler_executables", default={}, check_type=dict).get("cpp")
        if cxx:
            tc.cache_variables["CMAKE_CUDA_HOST_COMPILER"] = cxx
        tc.cache_variables["BUILD_TESTS"] = False
        tc.cache_variables["BUILD_BENCHMARKS"] = False
        tc.cache_variables["CUDF_BUILD_TESTUTIL"] = False
        tc.cache_variables["CUDF_BUILD_STREAMS_TEST_UTIL"] = False
        tc.cache_variables["CUDF_KVIKIO_REMOTE_IO"] = False
        tc.cache_variables["CUDA_WARNINGS_AS_ERRORS"] = False
        tc.cache_variables["DISABLE_DEPRECATION_WARNINGS"] = True
        tc.generate()
        CMakeDeps(self).generate()

    def _build_jobs(self):
        # Some libcudf translation units need several GB each under nvcc.
        jobs = build_jobs(self)
        try:
            with open("/proc/meminfo") as meminfo:
                mem_kb = int(next(line for line in meminfo if line.startswith("MemTotal")).split()[1])
            jobs = max(1, min(jobs, mem_kb // (4 * 1024 * 1024)))
        except (OSError, StopIteration, ValueError):
            pass
        return jobs

    def build(self):
        cmake = CMake(self)
        cmake.configure(build_script_folder="cpp")
        cmake.build(build_tool_args=[f"-j{self._build_jobs()}"])

    def package(self):
        copy(self, "LICENSE", self.source_folder, os.path.join(self.package_folder, "licenses"))
        cmake = CMake(self)
        cmake.install()

    def package_info(self):
        # CMake consumers use the configs libcudf installs; CMakeDeps must not generate its own.
        self.cpp_info.set_property("cmake_find_mode", "none")

        cudf = self.cpp_info.components["cudf"]
        # With components, Conan reads builddirs (added to CMAKE_PREFIX_PATH) from them only.
        cudf.builddirs = ["lib/cmake", "lib/rapids/cmake"]
        cudf.libs = ["cudf", "rmm", "rapids_logger", "kvikio", "nvcomp"]
        cudf.includedirs = ["include", "include/rapids"]
        cudf.system_libs = ["dl", "pthread"]
        cudf.requires = ["zlib::zlib"]
        cudf.defines = ["LIBCUDACXX_ENABLE_EXPERIMENTAL_MEMORY_RESOURCE"]
        self.runenv_info.prepend_path("LD_LIBRARY_PATH", os.path.join(self.package_folder, "lib"))
