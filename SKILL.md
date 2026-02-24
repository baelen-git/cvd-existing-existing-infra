---
name: cvd-existing-infra-lld
description: Generate a Cisco-grade Low Level Design (LLD) PDF for deploying Cisco Validated Designs (CVDs) onto pre-existing infrastructure with minimal manual work. Use when a user provides a CVD package directory, an explicit reusable configuration list, and infrastructure management access details, and needs inventory collection, CVD-to-environment mapping, UCSHCL validation, deviation tracking, and a final structured LLD deliverable.
---

# CVD Existing Infra LLD

## Overview

Produce a comprehensive LLD PDF and supporting artifacts by ingesting CVD documents/images, collecting current-state inventory, mapping CVD requirements to existing infrastructure, and documenting deviations with mitigation.

## Required Inputs

- Path to the directory containing CVD documents.
- List of resources to re-use. (optional)
- Path to YAML credentials/endpoints for infrastructure tooling, including:
  - IPAM
  - DNS 
  - Intersight 
  - Nexus Switch
  - Storage Array 
  - VPN details if required
  - Jumphost details if required

Path handling requirement:
- Always use an absolute path for `infra_mgmt_tools_access`.
- `intersight.isctl_config` may be absolute or relative. If relative, resolve it relative to the `infra_mgmt_tools_access` file directory, not the current shell directory.
- Before any direct `isctl` command, verify `ISCONFIG` points to an existing file.

## Run Workflow - follow in strict order

0. Validate connectivity

See if you can connect to all endpoints, set up the VPN connection using the cisco-secure-client-vpn skill if needed. If the VPN is already connected, do not connect again.

1. Ingest CVD Package

Read every document in the provided directory using the pdf skill. Covert each page to a picture and covert every PDF to text. Read the PDF as pictures and text, so you understand the diagrams. Make sure you get a comprehensive understanding of the CVD's topology, configuration requirements, and dependencies. Extract key data points such as required compute/network/storage resources, firmware/OS/driver versions, and any specific configuration settings. 

2. Inventory Existing Infrastructure

Build optimized queries that gather detailed inventory data about the current infrastructure from all the different endpoints. The configuration that you should extract is based on the configuration that the CVD wants to create, so we can see if there is any existing configuration available.

- For Intersight you must use isctl.
- For any direct `isctl` command in the shell, set and validate `ISCONFIG` first (resolved absolute path only), then run the query.
- Download the Intersight OpenAPI spec with `scripts/download_intersight_openapi.py`. Write to `artifacts/intersight/openapi.json` and `artifacts/intersight/openapi_metadata.json`, 
- Read `artifacts/intersight/openapi.json` to optimize Intersight queries. 
- For switches and storage arrays use SSH, do a full show run on the switch or equivilant. Same for the storage array. 
- For IPAM and DNS see if the user specified the recommended way to connect to those tools or figure out what is the best way.
- For HCL validation use `scripts/query_ucshcl.py`. Write to `artifacts/hcl/compatibility_response.json`, `artifacts/hcl/compatibility_payload.json`, `artifacts/hcl/hcl_dataset.json`, and `artifacts/hcl/hcl_query_log.json`.

Save structured inventory files in this canonical layout (do not rename output files):
- `artifacts/inventory/raw/intersight/*.json`
- `artifacts/inventory/raw/network/switch_inventory.txt`
- `artifacts/inventory/raw/storage/storage_inventory.txt`
- `artifacts/inventory/raw/ipam/ipam_inventory.json`
- `artifacts/inventory/raw/dns/dns_inventory.json`
- `artifacts/inventory/summary/inventory_summary.yaml`

3. Create implementation plan

Create the configuration to deploy the CVD onto my existing infrastructure.
Only re-use config/resources that have been provided by the user. 

- Intersight: create yaml manifests that can be applied with isctl. Use MoRef logic to reference other MO's, like specified https://isctl.netlify.app/4-bulk-operations/#specifying-relationships. Don't create manifest for existing resources. Split them into: 
  - `artifacts/implementation/intersight/pools.yaml`
  - `artifacts/implementation/intersight/policies.yaml`
  - `artifacts/implementation/intersight/profiles.yaml`
  - `artifacts/implementation/intersight/templates.yaml`
- Switches: create `artifacts/implementation/network/switch_commands.txt` with the exact cmd's you want to run.
- Storage Arrays: create `artifacts/implementation/storage/storage_commands.txt` with the exact cmds you want to run.
- IP Plan: create `artifacts/implementation/network/ip_plan.csv` with all IPs and DNS names you plan to use. Make sure the IPs are available in IPAM, the DNS names do not exist yet, and the IPs are not pingable.

4. Create LLD

Create an LLD that will show all the configuration that you will create and re-use in order to deploy the CVD. Write Markdown to `artifacts/lld/lld.md`.

Structure the LLD with these chapters:
- Executive Summary
- High Level Design
- Inventory Sources and Scope
- Configuration
  - Compute 
  - Network 
  - Storage 
- Firmware Matrix
- Deviations & Mitigations

### 4.1 Per Chapter Instructions
#### 4.1.1 Compute
Per table give an explanation of what it does and why you are configuring it like this.
Include tables for:
- Pools 
- Profiles
- Templates
- and a table for each policy you plan to create.
Show all values in the table that define the resource. Always put Name, Description, Organization. Don't put Moid's in the table. 

#### 4.1.2 Network
Per table give an explanation of what it does and why you are configuring it like this.
Include tables for:
- IP addresses
- VLANs
  Also show VLAN's that are already created and you are going to re-use
- Patches 
  Format: Source device, Source Port, Destination Device, Destination Port, VLANs allowed, configuration 
- Configuration
  Show the commands you plan tot execute on the switches, not a link to the file, but the actual commands.


#### 4.1.3 Storage
Per table give an explanation of what it does and why you are configuring it like this.
Include tables for:
- Volumes 
- Interfaces 
- Aggregates
- configuration
  Show the commands you plan tot execute on the storage array, not a link to the file, but the actual commands.

For each table, explain what it does and why it is configured this way.

#### 4.1.4 Firmware
summarizing firmware/OS/driver versions and UCSHCL validation results.

#### 4.1.5 Deviations
Document every deviation this table schema:
- `Deviation ID`
- `Description`
- `Reason`
- `Mitigation Plan`
- `Impact`

### 4.2 PDF Output

Produce a user-friendly PDF with professional layout (table of contents, headers/footers, consistent typography). Write the final PDF to `artifacts/lld/lld.pdf`.
Ensure diagrams/images from the CVD are referenced or recreated where necessary for clarity.
Make sure to add lots of text to explain the configuration you are proposing, don't only share the tables / config

Branding:
- Include the Cisco logo from `assets/cisco-logo.png` in the generated PDF cover/header.
- use color coding for the HCL and FW sections to highlight deviations. 

## Failure and Edge-Case Handling
If inventory data is incomplete, do not stop; instead:
- retry once
- insert placeholders in tables
- generate concrete remediation tasks
- keep the report fully readable and auditable

If CVD requirements conflict with current infrastructure:
- document as a deviation and use color coding
- include reason, mitigation, and impact
