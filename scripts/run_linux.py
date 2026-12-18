#!/usr/bin/env python3
"""Launch a verified official native build with isolated desktop state and saves."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from linux_workflow import (ROOT,RECEIPT,EU_ELF_SHA,digest,read_json,file_matches,
    validate_prepared,separate_code,xdg_paths,load_settings,write_json,clean_launch_environment)

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prepared',type=Path)
    parser.add_argument('--build-dir',type=Path)
    parser.add_argument('--save-root',type=Path)
    parser.add_argument('--state-root',type=Path,help='Isolate config/data/cache under this directory')
    parser.add_argument('--profile',choices=['strict-vulkan','development'])
    parser.add_argument('--disable-mlaa',action=argparse.BooleanOptionalAction,default=None,
                        help='Explicit development workaround; disables guest MLAA')
    parser.add_argument('--render-scale',type=int,choices=[1,2,3,4],default=None,
                        help='Render at 2x (2560x1440), 3x (3840x2160) or 4x (5120x2880) the PS3 resolution')
    parser.add_argument('--fps',type=int,choices=[30,60],default=None,
                        help='30 (default) holds the game in its 30 fps mode; 60 keeps its 60 fps mode')
    parser.add_argument('--fullscreen',action=argparse.BooleanOptionalAction,default=None,
                        help='Borderless full screen on the current display')
    parser.add_argument('--save-settings',action='store_true')
    parser.add_argument('--dry-run',action='store_true')
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        paths = xdg_paths(state_root=args.state_root)
        settings = load_settings(paths)
        prepared, manifest = validate_prepared(args.prepared or settings.get('prepared'))
        build = separate_code(args.build_dir or settings.get('build_dir',ROOT/'build/linux'),prepared)
        saves = Path(args.save_root or settings.get('save_root',paths['data']/'savedata')).expanduser().resolve()
        if saves.is_relative_to(prepared) or saves.is_relative_to((prepared/'assets').resolve()):
            raise ValueError('Save override must be outside prepared game data')
        if len(os.fsencode(saves)) >= 1024:
            raise ValueError('Save path exceeds the runtime 1023-byte limit')
        for path in paths.values():
            separate_code(path,prepared)
        profile = args.profile or settings.get('profile','development')
        disable_mlaa = args.disable_mlaa if args.disable_mlaa is not None else settings.get('disable_mlaa',False)
        render_scale = args.render_scale if args.render_scale is not None else settings.get('render_scale',1)
        fullscreen = args.fullscreen if args.fullscreen is not None else settings.get('fullscreen',False)
        fps = args.fps if args.fps is not None else settings.get('fps',30)
        env = clean_launch_environment(paths,prepared,saves,profile,disable_mlaa,render_scale,fullscreen,fps)
        receipt = read_json(build/RECEIPT)
        binary = build/'tokyojungle'
        if (receipt.get('schema') != 1 or receipt.get('elf_sha256') != EU_ELF_SHA
            or receipt.get('renderer') != 'official-vulkan' or Path(receipt.get('binary','')).resolve() != binary):
            raise ValueError('Official build receipt identity/profile mismatch; rebuild with build_linux.py')
        separate_code(binary,prepared)
        file_matches(binary,receipt['binary_sha256'])
        with binary.open('rb') as stream:
            if stream.read(5) != b'\x7fELF\x02':
                raise ValueError('Native executable is not an ELF64 build')
        if not os.access(binary,os.X_OK):
            raise ValueError('Native executable lacks execute permission')
        command = [str(binary),'input/EBOOT.ELF']
        # Only explicitly set environment values are printed; never dump ambient credentials.
        plan = dict(command=command,cwd=str(prepared),profile=profile,
            environment={key:env[key] for key in ('PS3_VFS_ROOT','PS3_SAVEDATA_ROOT','TJ_RENDERER',
                         'XDG_CONFIG_HOME','XDG_DATA_HOME','XDG_CACHE_HOME','PS3RECOMP_VK_WINDOW',
                         'PS3RECOMP_VKB_POLICY','PS3RECOMP_SPIRV_CACHE')})
        if disable_mlaa:
            plan['environment']['TJ_DISABLE_MLAA'] = '1'
            plan['environment']['PS3RECOMP_VK_POST_AA'] = 'fxaa'
        for key in ('PS3RECOMP_VK_RENDER_SCALE','VK_DRAW_BATCH','PS3RECOMP_FULLSCREEN','TJ_FLIP_PROMOTE','TJ_FLIP30_LIMIT','TJ_FLIP_HOLD30'):
            if key in env:
                plan['environment'][key] = env[key]
        if args.dry_run:
            print(json.dumps(plan,indent=2)); return 0
        for path in (*paths.values(),saves,paths['cache']/'spirv'):
            path.mkdir(parents=True,exist_ok=True,mode=0o700)
        if args.save_settings:
            write_json(paths['config']/'linux.json',dict(prepared=str(prepared),build_dir=str(build),
                save_root=str(saves),profile=profile,disable_mlaa=disable_mlaa,
                render_scale=render_scale,fullscreen=fullscreen,fps=fps))
        print('Launching experimental Vulkan profile: '+profile+
              ('; guest MLAA explicitly disabled' if disable_mlaa else '')+
              (f'; render scale {render_scale}x' if render_scale > 1 else '')+
              ('; 60 fps mode' if fps == 60 else ''),flush=True)
        return subprocess.run(command,cwd=prepared,env=env).returncode
    except (OSError,ValueError,KeyError,TypeError) as error:
        print('Native launch failed:',error,file=sys.stderr)
        return 1

if __name__ == '__main__':
    sys.exit(main())
