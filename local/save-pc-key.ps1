# Creates an access key for the read-only AWS user "sermon-audio-pc" and saves it as the AWS CLI
# profile "sermon-audio", without printing it. Run once, while signed in with `aws login`.
$aws = "C:\Program Files\Amazon\AWSCLIV2\aws.exe"
$k = & $aws iam create-access-key --user-name sermon-audio-pc --output json | ConvertFrom-Json
if (-not $k) { Write-Host "Could not create the key (are you signed in with aws login?)"; exit 1 }
& $aws configure set aws_access_key_id $k.AccessKey.AccessKeyId --profile sermon-audio
& $aws configure set aws_secret_access_key $k.AccessKey.SecretAccessKey --profile sermon-audio
& $aws configure set region us-east-1 --profile sermon-audio
$who = & $aws sts get-caller-identity --profile sermon-audio --query Arn --output text
Write-Host "Saved. The PC now reads the sermon table as: $who"
