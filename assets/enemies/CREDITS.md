# Enemy sprite credits

`zombie_sergeant_sheet.png`: the Zombie Sergeant (shotgun guy) from DOOM
(id Software, 1993), ripped and laid out as a sheet by **Falcon Delta**.
Magenta is the sheet's transparent key. The artwork is id Software's; it is
here only to test the enemy-sprite path of the free-roam ROM.

## Building the ROM with the enemy

One step: `tools\freeroam\build_enemy_rom.bat` (or `bash tools/freeroam/build_enemy_rom.sh`
in WSL) packs, builds `tools/freeroam/out/e1m1_route12_enemy.gg` and copies
it to a USB-connected Android phone's Download folder if one is attached.
By hand:

The enemy is packed onto an existing route pack (it needs the bake's
lattice, the soup for its depth table, and the pack's tile bank, whose three
least used palette-1 colours it takes over):

    python3 tools/freeroam/pack_enemy.py BAKE/pack BAKE/pack_enemy \
        --bake BAKE --soup build/meshbake/e1m1_route.soup \
        --sheet assets/enemies/zombie_sergeant_sheet.png
    FR_MAIN=main_fr_persp_gg.c FR_CFLAGS=-DFR_ENEMY \
        bash tools/freeroam/build_freeroam_rom.sh BAKE/pack_enemy OUT.gg 512

`--device cuda` speeds up the depth bake (torch); it is cached in
`pack_enemy/depth.npy`.
