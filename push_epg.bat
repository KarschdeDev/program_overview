@echo off
echo Generating EPG...
python generate_epg.py
if errorlevel 1 (
    echo ERROR: EPG generation failed
    pause
    exit /b 1
)

echo.
echo Pushing to GitHub...
git add output/epg.xml.gz
git diff --staged --quiet && (
    echo No changes to push.
) || (
    git commit -m "Update EPG %date% %time%"
    git push
    echo Done.
)
pause
