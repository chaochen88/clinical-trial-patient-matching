#!/bin/bash
# Launch once from WSL with a signed-in AWS CLI profile and a local SSH key.
set -euo pipefail
export AWS_PROFILE=${AWS_PROFILE:-matching} AWS_REGION=us-east-2 AWS_PAGER=""
export PATH="$HOME/.local/bin:$PATH"
aws sts get-caller-identity --query Account --output text
name=clinical-screening
instance_type=${INSTANCE_TYPE:-m7i-flex.large}
existing=$(aws ec2 describe-instances --filters Name=tag:Name,Values="$name" Name=instance-state-name,Values=pending,running,stopping,stopped --query 'Reservations[].Instances[].InstanceId' --output text)
if [[ -n "$existing" ]]; then echo "Already exists $existing"; exit 1; fi
ami=$(aws ec2 describe-images --owners 099720109477 --filters 'Name=name,Values=ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-amd64-server-*' Name=state,Values=available --query 'sort_by(Images,&CreationDate)[-1].ImageId' --output text)
[[ "$ami" == ami-* ]]
ip=$(curl -4fsS https://checkip.amazonaws.com)
[[ "$ip" =~ ^[0-9.]+$ ]]
install -d -m 700 ~/.ssh
key="$HOME/.ssh/$name"
if [[ ! -e "$key" ]]; then ssh-keygen -q -t ed25519 -N '' -f "$key"; fi
stamp=$(date +%s)
aws ec2 import-key-pair --key-name "$name-$stamp" --public-key-material "fileb://$key.pub"
group=$(aws ec2 create-security-group --group-name "$name-$stamp" --description "Clinical screening" --query GroupId --output text)
aws ec2 authorize-security-group-ingress --group-id "$group" --protocol tcp --port 22 --cidr "$ip/32"
aws ec2 run-instances --image-id "$ami" --instance-type "$instance_type" --count 1 --key-name "$name-$stamp" --security-group-ids "$group" --associate-public-ip-address --metadata-options HttpTokens=required,HttpPutResponseHopLimit=1 --block-device-mappings 'DeviceName=/dev/sda1,Ebs={VolumeSize=60,VolumeType=gp3,Encrypted=true,DeleteOnTermination=true}' --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=$name}]" --query 'Instances[0].[InstanceId,PublicIpAddress,SecurityGroups[0].GroupId]' --output text
