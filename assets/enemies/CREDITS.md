# Enemy sprite credits

## E1M1's monsters (the default build)

The monsters, where they stand, how they face and how they behave are from
DOOM (id Software, 1993): the zombieman (POSS), shotgun sergeant (SPOS),
imp (TROO) and the imp's fireball (BAL1) sprites and E1M1's THINGS. None of
it is in this repo: `tools/freeroam/pack_enemy.py --doom SOURCE` rips the
sprites (all eight rotations, mirrored pairs included, with their offsets)
and reads the map from your own copy of the game at build time, a WAD or a
folder of its lumps (the `Doom 1` folder of the Doom_Decompiled_Advenced
archive), and writes them only into the build folder and the ROM. Do not
commit WAD-derived files (the WAD, the archive, the packed sprites or the
preview PNGs) to the repo.

## The sergeant sheet (the earlier one-enemy build)

`zombie_sergeant_sheet.png`: the Zombie Sergeant (shotgun guy) from DOOM
(id Software, 1993), ripped and laid out as a sheet by **Falcon Delta**.
Magenta is the sheet's transparent key. The artwork is id Software's; it is
here only to test the enemy-sprite path of the free-roam ROM.

## Building the ROM with the enemies

One step: `tools\freeroam\build_enemy_rom.bat [SOURCE]` (or
`bash tools/freeroam/build_enemy_rom.sh SOURCE` in WSL). SOURCE is a Doom
WAD, a folder of its lumps, the Doom_Decompiled_Advenced `.rar` (the .bat
extracts its `Doom 1` folder to `%TEMP%` and removes it after; default
`assets\Doom_Decompiled_Advenced.rar`), or the sheet PNG. It packs E1M1's
monsters at skill 3 (Hurt Me Plenty; `SKILL=1..5` for another), builds
`tools/freeroam/out/e1m1_route12_hmp.gg` (`e1m1_route12_enemy.gg` for the
sheet) with a top-down picture of where the monsters stand
(`..._monsters.png`), and copies the ROM to a USB-connected Android phone's
Download folder if one is attached. By hand:

    python3 tools/freeroam/pack_enemy.py BAKE/pack BAKE/pack_e1m1 \
        --bake BAKE --soup build/meshbake/e1m1_route.soup \
        --doom "PATH/Doom 1" --skill 3 --png e1m1_monsters.png
    FR_MAIN=main_fr_persp_gg.c FR_CFLAGS=-DFR_ENEMY \
        bash tools/freeroam/build_freeroam_rom.sh BAKE/pack_e1m1 OUT.gg 512

(`--sheet assets/enemies/zombie_sergeant_sheet.png` in place of `--doom`
for the one sergeant.) The packer needs the bake's lattice, the soup for its
depth table, and the pack's tile bank, whose least used palette-1 colours it
takes over for the sprites. `--device cuda` speeds up the depth bake
(torch); it is cached in the output folder's `depth.npy`, and the build
scripts reuse one from another pack of the same bake.
`tools/freeroam/doom_place.py SOURCE BAKE --png OUT.png` lists which
monsters fit on the walkable lattice and which are dropped, and why.
