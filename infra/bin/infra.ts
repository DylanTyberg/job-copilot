#!/usr/bin/env node
import * as cdk from 'aws-cdk-lib/core';
import { buildApp } from '../lib/job-copilot-app';

buildApp(new cdk.App());
