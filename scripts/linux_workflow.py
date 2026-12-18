"""Shared native developer workflow checks. Standard library only; no licence input."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import struct

ROOT = Path(__file__).resolve().parents[2]
TITLE = ROOT / 'tokyojungle'
EU_ELF_SHA = 'afd07ed514f7812029e7a12c3c9d843f9f5ddfb008558d7c02bdc3741c4a83f0'
EDAT_SHA = '0a44dc2b9a4cfbf369499a89fed28bcf2ac7a0544f3bf07e19acdeb55d3c4d85'
RECEIPT = 'native-build.json'

def digest(path):
    result = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(4 << 20), b''):
            result.update(block)
    return result.hexdigest()

def read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError) as error:
        raise ValueError('Cannot read JSON: ' + str(path)) from error

def file_matches(path, expected, size=None):
    if not path.is_file() or (size is not None and path.stat().st_size != size):
        raise ValueError('Missing file or wrong size: ' + str(path))
    if digest(path) != expected:
        raise ValueError('File identity mismatch: ' + str(path))

def sfo_title(path):
    data = path.read_bytes()
    try:
        if data[:4] != b'\0PSF':
            raise ValueError('Invalid SFO magic')
        keys, values, count = struct.unpack_from('<III', data, 8)
        if count > 4096:
            raise ValueError('Invalid SFO entry count')
        for i in range(count):
            key, kind, size, capacity, offset = struct.unpack_from('<HHIII',data,20+16*i)
            if keys+key >= len(data) or values+offset+size > len(data):
                raise ValueError('Invalid SFO entry bounds')
            name = data[keys+key:].split(b'\0',1)[0]
            if name == b'TITLE_ID':
                return data[values+offset:values+offset+size].rstrip(b'\0').decode('ascii')
    except (struct.error, UnicodeError) as error:
        raise ValueError('Malformed PARAM.SFO') from error
    raise ValueError('PARAM.SFO lacks TITLE_ID')

def validate_prepared(path):
    if path is None:
        raise ValueError('Specify --prepared with an authenticated preparation output')
    root = Path(path).expanduser().resolve()
    manifest = read_json(root/'manifest.json')
    if manifest.get('title_id') != 'NPEA00275' or manifest.get('elf_sha256') != EU_ELF_SHA:
        raise ValueError('Prepared manifest is not the verified EU input')
    file_matches(root/'input/EBOOT.ELF',EU_ELF_SHA)
    if sfo_title(root/'input/PARAM.SFO') != 'NPEA00275':
        raise ValueError('PARAM.SFO title identity mismatch')
    if not manifest.get('originals_sha256_unchanged'):
        raise ValueError('Manifest lacks original-input verification')
    files = manifest.get('files',{})
    if len(files) != 1689 or sum(item['size'] for item in files.values()) != 4598556544:
        raise ValueError('Manifest does not contain the verified EU package file catalog')
    overlay = manifest.get('authenticated_overlay',{})
    if set(overlay) != {'USRDIR/data/tj.edat'}:
        raise ValueError('Missing or unsupported authenticated overlay')
    item = overlay['USRDIR/data/tj.edat']
    if item.get('plain_sha256') != EDAT_SHA or item.get('plain_size') != 22 or item.get('block_hash_verified') is not True:
        raise ValueError('EDAT authentication identity mismatch')
    for name, item in files.items():
        parts = PurePosixPath(name).parts
        if not parts or name != '/'.join(parts) or name.startswith('/') or any(p in ('.','..') for p in parts):
            raise ValueError('Unsafe manifest file path')
        if name in overlay:
            file_matches(root/'assets'/name,EDAT_SHA,22)
        else:
            file_matches(root/'assets'/name,item['source_sha256'],item['size'])
    file_matches(root/'input/PARAM.SFO',files['PARAM.SFO']['source_sha256'])
    return root, manifest

def separate_code(path, prepared):
    resolved = Path(path).expanduser().resolve()
    if resolved.is_relative_to(prepared) or resolved.is_relative_to((prepared/'assets').resolve()):
        raise ValueError('Builds and executable code must be outside the prepared game-data tree')
    return resolved

def xdg_paths(env=None, state_root=None):
    env = os.environ if env is None else env
    home = Path(env.get('HOME',str(Path.home()))).expanduser()
    if state_root:
        state = Path(state_root).expanduser().resolve()
        return {key:state/name for key,name in [('config','config'),('data','data'),('cache','cache')]}
    result = {}
    for kind, variable, default in [('config','XDG_CONFIG_HOME',home/'.config'),
                                   ('data','XDG_DATA_HOME',home/'.local/share'),
                                   ('cache','XDG_CACHE_HOME',home/'.cache')]:
        value = Path(env.get(variable,str(default))).expanduser()
        if not value.is_absolute():
            raise ValueError(variable + ' must be an absolute path')
        result[kind] = value/'tokyojungle'
    return result

def load_settings(paths):
    path = paths['config']/'linux.json'
    if not path.exists():
        return {}
    settings = read_json(path)
    typed = {'disable_mlaa','fullscreen','render_scale','fps'}
    if not isinstance(settings,dict) or set(settings)-({'prepared','build_dir','save_root','profile'}|typed):
        raise ValueError('Unsupported Linux launcher settings')
    if any(not isinstance(value,str) for key,value in settings.items() if key not in typed):
        raise ValueError('Linux launcher settings must be strings')
    for key in ('disable_mlaa','fullscreen'):
        if key in settings and not isinstance(settings[key],bool):
            raise ValueError(key+' setting must be boolean')
    if 'fps' in settings and (type(settings['fps']) is not int or settings['fps'] not in (30,60)):
        raise ValueError('fps setting must be 30 or 60')
    if 'render_scale' in settings and (type(settings['render_scale']) is not int or settings['render_scale'] not in RENDER_SCALES):
        raise ValueError('render_scale setting must be 1 to 4')
    return settings

def write_json(path, value):
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    temporary = path.with_name(path.name+'.tmp')
    # Exclusive creation avoids following a pre-existing temporary symlink.
    with temporary.open('x') as stream:
        json.dump(value,stream,indent=2)
        stream.write('\n')
    temporary.replace(path)

RENDER_SCALES = (1,2,3,4)

def clean_launch_environment(paths, prepared, saves, profile, disable_mlaa=False, render_scale=1, fullscreen=False, fps=30):
    # Keep desktop session/driver discovery, never inherit game debug/bypass knobs or keys.
    keep = {'PATH','HOME','USER','LOGNAME','LANG','DISPLAY','WAYLAND_DISPLAY',
            'XAUTHORITY','XDG_RUNTIME_DIR','DBUS_SESSION_BUS_ADDRESS','TERM',
            'PULSE_SERVER','PIPEWIRE_REMOTE','VK_ICD_FILENAMES','VK_DRIVER_FILES',
            'DRI_PRIME','__NV_PRIME_RENDER_OFFLOAD','__GLX_VENDOR_LIBRARY_NAME',
            'SDL_GAMECONTROLLERCONFIG','SDL_GAMECONTROLLERCONFIG_FILE','SDL_JOYSTICK_HIDAPI',
            'SDL_VIDEODRIVER','SDL_AUDIODRIVER','SDL_IM_MODULE','XMODIFIERS',
            'SteamAppId','SteamGameId','STEAM_COMPAT_CLIENT_INSTALL_PATH','STEAM_RUNTIME',
            'STEAM_GAMEPADUI','STEAM_INPUT','SDL_JOYSTICK_DEVICE'}
    env = {key:value for key,value in os.environ.items() if key in keep or key.startswith('LC_')}
    env.update(XDG_CONFIG_HOME=str(paths['config']),XDG_DATA_HOME=str(paths['data']),
               XDG_CACHE_HOME=str(paths['cache']),PS3_VFS_ROOT=str(prepared/'assets'),
               PS3_SAVEDATA_ROOT=str(saves),TJ_RENDERER='vulkan',PS3RECOMP_VK_WINDOW='1',
               PS3RECOMP_SPIRV_CACHE=str(paths['cache']/'spirv'))
    # Press START once on Survival's post-load card, which renders blank on Linux.
    env['TJ_AUTO_START'] = '1'
    policies = {'strict-vulkan':'strict','development':'development-gpu-depth'}
    if profile not in policies:
        raise ValueError('Unsupported renderer profile')
    env['PS3RECOMP_VKB_POLICY'] = policies[profile]
    if disable_mlaa:
        if profile != 'development':
            raise ValueError('--disable-mlaa requires the explicit development profile')
        env['TJ_DISABLE_MLAA'] = '1'
        # Host FXAA on the GPU stands in for the skipped SPU MLAA.
        env['PS3RECOMP_VK_POST_AA'] = 'fxaa'
    if render_scale not in RENDER_SCALES:
        raise ValueError('Render scale must be 1 to 4')
    if render_scale > 1:
        # Targets at 2x-4x the PS3's size; the guest keeps its own coordinates.
        env['PS3RECOMP_VK_RENDER_SCALE'] = str(render_scale)
        # One submission per batch of draws instead of a GPU wait per draw:
        # the larger targets made those waits cost the frame rate.
        env['VK_DRAW_BATCH'] = '1'
    if fullscreen:
        env['PS3RECOMP_FULLSCREEN'] = '1'
    if fps not in (30,60):
        raise ValueError('fps must be 30 or 60')
    if fps == 30:
        # The game would otherwise switch itself between 60 and 30.
        env['TJ_FLIP_HOLD30'] = '1'
    if fps == 60:
        # The game drops to 30 fps on a missed frame and returns to 60 only on
        # a signal this port's FIFO never gave; supply it, and drop to 30 only
        # when all of the last nine frames missed (LasVola's tested settings).
        env['TJ_FLIP_PROMOTE'] = '1'
        env['TJ_FLIP30_LIMIT'] = '9'
    return env
