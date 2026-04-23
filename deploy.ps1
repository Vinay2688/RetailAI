# deploy.ps1
Write-Host "Zipping project..."
Compress-Archive -Path * -DestinationPath deploy.zip -Force

Write-Host "Deploying to Azure..."
az webapp deployment source config-zip `
  --name retail-webapp `
  --resource-group resource_group1 `
  --src deploy.zip

Write-Host "Cleaning up..."
Remove-Item deploy.zip

Write-Host "Done!"