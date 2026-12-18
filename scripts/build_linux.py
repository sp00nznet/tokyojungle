#!/usr/bin/env python3
"""Build the official native title target using Clang/Ninja, with verified EU inputs."""
import argparse
import json
import os
from pathlib import Path
import hashlib
import re
import shutil
import subprocess
import sys
from linux_workflow import (ROOT,TITLE,RECEIPT,EU_ELF_SHA,digest,validate_prepared,
                            separate_code,write_json,read_json,file_matches)

DIAGNOSTICS = ('TJ_ENABLE_SPU_TRACE','TJ_ENABLE_SPU_LS_DIAGNOSTICS',
    'TJ_DIAG_GEOMETRY_FAST_DRAIN','TJ_DIAG_SPU_DIRECT_TAIL','TJ_DIAG_TASK9A00_DIRECT_TAIL',
    'TJ_DIAG_TASK9A00_HOT_LOOP_TAIL','TJ_TASK9A00_HOT_LOOP_TAIL')

def validate_spu_generation(prepared, manifest_path):
    manifest = read_json(manifest_path)
    if manifest.get('schema') != 'tj-spu-generation-manifest/1' or manifest.get('input_elf',{}).get('sha256') != EU_ELF_SHA:
        raise ValueError('SPU generation manifest identity/schema mismatch')
    backports = {entry['what'] for entry in manifest.get('backports',[])}
    if not {'compute_link_returns basic-block scan','RI10_TABLE orbi 0x06, xorhi 0x45, xorbi 0x46'} <= backports:
        raise ValueError('SPU generation lacks the required link-return and RI10 backports')
    if set(manifest.get('tools',{})) != {'finder','lifter_wrapper','pinned_lifter','pinned_disasm',
            'upstream_disasm_reference','spu_helpers','registry'}:
        raise ValueError('SPU generation tool provenance is incomplete')
    for tool in manifest['tools'].values():
        path = ROOT/tool['path']
        if not path.resolve().is_relative_to(ROOT):
            raise ValueError('SPU provenance tool path escapes the developer checkout')
        file_matches(path,tool['sha256'])
    images = manifest.get('images',[])
    if len(images) != 18 or {image['image_id'] for image in images} != set(range(1,19)):
        raise ValueError('SPU generation manifest must cover image IDs 1 through 18')
    eboot = (prepared/'input/EBOOT.ELF').read_bytes()
    names = set()
    for image in images:
        name = image['name']
        if not re.fullmatch(r'[A-Za-z0-9_]+',name) or name in names or image.get('undecoded_ri10_left') != 0:
            raise ValueError('Invalid, duplicate or undecoded SPU generation image')
        names.add(name)
        offset = int(image['eboot_offset'],16)
        size = image['size']
        if offset < 0 or size <= 0 or offset+size > len(eboot):
            raise ValueError('SPU image outside verified ELF')
        if hashlib.sha256(eboot[offset:offset+size]).hexdigest() != image['image_sha256']:
            raise ValueError('SPU embedded image identity mismatch: '+name)
        folder = TITLE/'generated/spu_lifted'/name
        for filename,field in [('spu_recomp.c','spu_recomp_c_sha256'),
                               ('spu_recomp.h','spu_recomp_h_sha256'),
                               ('functions.json','functions_json_sha256')]:
            try:
                file_matches(folder/filename,image[field])
            except ValueError as error:
                raise ValueError('Stale generated SPU '+name+'/'+filename+
                    '; integrate the model owner corrected generation before building') from error
    return digest(manifest_path)

def preflight():
    required = ['tokyojungle/CMakeLists.txt','ps3recomp/CMakeLists.txt',
        'tokyojungle/generated/ppu_recomp.h','tokyojungle/src/gen/ppu_hle_nids.cpp',
        'tokyojungle/src/gen/spu_workloads.c','ps3recomp/vulkan-bridge/CMakeLists.txt',
        'ps3recomp/vulkan-bridge/bridge/rsx_vk_bridge.c','ps3recomp/vulkan-bridge/bundle/build-bundle.sh',
        'research/Vulkan-Headers/include/vulkan/vulkan.h']
    for name in required:
        if not (ROOT/name).is_file():
            raise ValueError('Required native/generated source unavailable: '+name)
    if not list((TITLE/'generated').glob('ppu_recomp_*.cpp')):
        raise ValueError('Generated PPU sources missing; run the reviewed generation pipeline first')
    if len(list((TITLE/'generated/spu_lifted').glob('*/spu_recomp.c'))) != 18:
        raise ValueError('Expected all 18 generated SPU images; await the model owner generation prerequisite')
    tools = {}
    for name in ('cmake','ninja','clang','clang++'):
        tools[name] = shutil.which(name)
        if tools[name] is None:
            raise ValueError('Required build tool unavailable: '+name)
    return tools

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prepared',type=Path,required=True)
    parser.add_argument('--build-dir',type=Path,default=ROOT/'build/linux')
    parser.add_argument('--jobs',type=int,default=2,help='Parallel compiler jobs (large generated files; default 2)')
    parser.add_argument('--spu-manifest',type=Path,default=ROOT/'evidence/model-fix-spu-generation-manifest.json')
    parser.add_argument('--dry-run',action='store_true')
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        prepared, manifest = validate_prepared(args.prepared)
        build = separate_code(args.build_dir,prepared)
        if args.jobs < 1:
            raise ValueError('--jobs must be positive')
        tools = preflight()
        generation_hash = validate_spu_generation(prepared,args.spu_manifest)
        configure = [tools['cmake'],'-S',str(TITLE),'-B',str(build),'-G','Ninja',
            '-DCMAKE_BUILD_TYPE=RelWithDebInfo','-DCMAKE_C_COMPILER='+tools['clang'],
            '-DCMAKE_CXX_COMPILER='+tools['clang++'],'-DCMAKE_EXPORT_COMPILE_COMMANDS=ON',
            '-DPS3RECOMP_DIR='+str(ROOT/'ps3recomp'),'-DTJ_ENABLE_SPU=ON',
            '-DTJ_ENABLE_GENERATED_VM_FAST_ACCESS=OFF',
            '-DPS3RECOMP_RSX_VULKAN_BRIDGE=ON','-DTJ_ENABLE_VULKAN_BRIDGE=ON',
            '-DPS3RECOMP_BUILD_TESTS=OFF','-DPS3RECOMP_BUILD_GRAPHICS_TESTS=OFF',
            '-DCMAKE_C_FLAGS=','-DCMAKE_CXX_FLAGS=',
            '-DCMAKE_EXE_LINKER_FLAGS=','-DCMAKE_C_FLAGS_RELWITHDEBINFO=-O2 -g -DNDEBUG',
            '-DCMAKE_CXX_FLAGS_RELWITHDEBINFO=-O2 -g -DNDEBUG']
        configure.extend('-D'+name+'=OFF' for name in DIAGNOSTICS)
        compile_cmd = [tools['cmake'],'--build',str(build),'--target','tokyojungle','--parallel',str(args.jobs)]
        plan = dict(configure=configure,build=compile_cmd,prepared=str(prepared),
                    renderer='official-vulkan',target='tokyojungle',
                    spu_manifest=str(args.spu_manifest.resolve()),spu_manifest_sha256=generation_hash)
        if args.dry_run:
            print(json.dumps(plan,indent=2)); return 0
        # Remove a previous success receipt before attempting a potentially failing rebuild.
        (build/RECEIPT).unlink(missing_ok=True)
        subprocess.run(configure,check=True,cwd=ROOT)
        subprocess.run(compile_cmd,check=True,cwd=ROOT)
        binary = build/'tokyojungle'
        if not binary.is_file():
            raise ValueError('Official target did not produce '+str(binary))
        sources = {str(TITLE/'CMakeLists.txt'),str(ROOT/'ps3recomp/CMakeLists.txt')}
        for entry in json.loads((build/'compile_commands.json').read_text()):
            path = Path(entry['file'])
            if not path.is_absolute():
                path = Path(entry['directory'])/path
            sources.add(str(path.resolve()))
        deps = subprocess.run([tools['ninja'],'-C',str(build),'-t','deps'],
                              capture_output=True,text=True,check=True)
        for line in deps.stdout.splitlines():
            if line.startswith('    '):
                path = Path(line.strip())
                if not path.is_absolute():
                    path = build/path
                if path.is_file():
                    sources.add(str(path.resolve()))
        # The external bundle has a separate compiler recipe; include its inputs explicitly.
        for folder in (ROOT/'ps3recomp/vulkan-bridge/bundle',ROOT/'ps3recomp/vulkan-bridge/patches',
                       ROOT/'ps3recomp/vulkan-bridge/bridge',ROOT/'ps3recomp-upstream/libs/video',
                       ROOT/'research/Vulkan-Headers/include'):
            for path in folder.rglob('*'):
                if path.is_file() and path.suffix in ('.c','.cpp','.h','.hpp','.sh','.patch','.txt'):
                    if 'out' not in path.parts and 'obj' not in path.parts:
                        sources.add(str(path.resolve()))
        bundle_manifest = build/'ps3recomp/graphics/bundle/manifest.txt'
        bundle_object = bundle_manifest.with_name('rsx_vk_engine_bundle.o')
        if not bundle_manifest.is_file() or not bundle_object.is_file():
            raise ValueError('Official graphics bundle provenance is missing')
        source_hashes = {name:digest(name) for name in sorted(sources)}
        receipt = dict(schema=1,**plan,binary=str(binary),binary_sha256=digest(binary),
            elf_sha256=manifest['elf_sha256'],manifest_sha256=digest(prepared/'manifest.json'),
            source_sha256=source_hashes,cmake_cache_sha256=digest(build/'CMakeCache.txt'),
            bundle_manifest_sha256=digest(bundle_manifest),bundle_object_sha256=digest(bundle_object),
            compiler_versions={key:subprocess.run([value,'--version'],capture_output=True,text=True,check=True).stdout.splitlines()[0]
                               for key,value in tools.items()})
        write_json(build/RECEIPT,receipt)
        print('Official native target ready:',binary)
        return 0
    except (OSError,ValueError,KeyError,TypeError,subprocess.CalledProcessError) as error:
        print('Native build failed:',error,file=sys.stderr)
        return 1

if __name__ == '__main__':
    sys.exit(main())
