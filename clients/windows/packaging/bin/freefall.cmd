@echo off
rem freefall.cmd on PATH: run the bundled Freefall CLI from any folder.
rem Unlike the Start menu launcher in the install folder, this forwards its
rem arguments directly, so commands such as "freefall settings ui" work.
"%~dp0..\brain\python\python.exe" -I -B -m freefall.cli %*
