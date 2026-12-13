"""GraphQL operations for Twitch API interactions."""

from __future__ import annotations

from .constants import GQLOperation


# Optional account-specific channel check; keep existing persisted stream reads intact.
CHANNEL_BAN_QUERY = """
query ChannelBanStatus($channelID: ID!) {
    user(id: $channelID) {
        id
        self { banStatus { isPermanent expiresAt } }
    }
}
"""

# Optional account-specific discovery: live channels the account follows.
FOLLOWED_LIVE_QUERY = """
query FollowedLiveChannels {
    currentUser {
        followedLiveUsers(first: 100) { edges { node { id login } } }
    }
}
"""

# Open Reward Campaigns have no persisted hashes; the queries below are plain inline queries.
REWARD_CAMPAIGNS_QUERY = """
query RewardCampaigns {
    rewardCampaignsAvailableToUser {
        id name status startsAt endsAt isSitewide
        rewardGroups {
            id
            unlockRequirements { minuteWatchedGoal subsGoal }
            categories { id displayName slug boxArtURL }
            rewards { id name thumbnailImage { image1xURL } }
        }
    }
}
"""

# Keep optional artwork out of the catalog: an unsupported field must not hide rewards.
REWARD_ARTWORK_QUERY = """
query RewardCampaignArtwork {
    rewardCampaignsAvailableToUser {
        id image { image1xURL }
        rewardGroups {
            id
            rewards { id bannerImage { image1xURL } }
        }
    }
}
"""

REWARD_PROGRESS_QUERY = """
query RewardCampaignProgress {
    currentUser {
        inventory {
            viewerRewardDropCampaignsInProgress {
                id
                rewardGroups { id self { status currentMinutesWatched grantCount nextEligibleAt } }
            }
        }
    }
}
"""

# `currentWindow` and `dropDetail.badge` are accepted under viewerRewardDropCampaignsInProgress
# (live probe 2026-11-21). `dropDetail` is rejected on rewardCampaignsAvailableToUser rewards,
# so badge info only exists once a campaign is in progress. These hints stay in their own
# query so a future rejection only loses them and never the progress reading.
REWARD_HINTS_QUERY = """
query RewardCampaignHints {
    currentUser {
        inventory {
            viewerRewardDropCampaignsInProgress {
                rewardGroups {
                    id
                    self { currentWindow { expiresAt } }
                    rewards { id dropDetail { badge { setID } } }
                }
            }
        }
    }
}
"""

# After the final grant Twitch drops a campaign from viewerRewardDropCampaignsInProgress and
# lists it here with status COMPLETED (live probe; no other status seen). Its own query, like
# the hints, so a rejection only loses this list.
REWARD_COMPLETED_QUERY = """
query CompletedRewardCampaigns {
    currentUser {
        inventory {
            completedRewardCampaigns { id status }
        }
    }
}
"""


GQL_OPERATIONS: dict[str, GQLOperation] = {
    # returns stream information for a particular channel
    "GetStreamInfo": GQLOperation(
        "VideoPlayerStreamInfoOverlayChannel",
        "198492e0857f6aedead9665c81c5a06d67b25b58034649687124083ff288597d",
        variables={
            "channel": ...,  # channel login
        },
    ),
    # can be used to claim channel points
    "ClaimCommunityPoints": GQLOperation(
        "ClaimCommunityPoints",
        "46aaeebe02c99afdf4fc97c7c0cba964124bf6b0af229395f1f6d1feed05b3d0",
        variables={
            "input": {
                "claimID": ...,  # points claim_id
                "channelID": ...,  # channel ID as a str
            },
        },
    ),
    # idle watching: join a raid that starts on the idle-watched channel; sent once (single_attempt)
    "JoinRaid": GQLOperation(
        "JoinRaid",
        "c6a332a86d1087fbbb1a8623aa01bd1313d2386e7c63be60fdb2d1901f01a4ae",
        variables={
            "input": {
                "raidID": ...,  # raid id from the raid topic
            },
        },
    ),
    # idle watching: bet channel points on a prediction outcome; sent once (single_attempt)
    "MakePrediction": GQLOperation(
        "MakePrediction",
        "b44682ecc88358817009f20e69d75081b1e58825bb40aa53d5dbadcc17c881d8",
        variables={
            "input": {
                "eventID": ...,  # prediction event id
                "outcomeID": ...,  # outcome id
                "points": ...,  # int, Twitch takes 10..250000
                "transactionID": ...,  # random hex, one per bet
            },
        },
    ),
    # idle watching: claim a community moment; the reply field is claimCommunityMoment; sent once (single_attempt)
    "CommunityMomentCallout_Claim": GQLOperation(
        "CommunityMomentCallout_Claim",
        "e2d67415aead910f7f9ceb45a77b750a1e1d9622c936d832328a0689e054db62",
        variables={
            "input": {
                "momentID": ...,  # moment id from the community moments topic
            },
        },
    ),
    # can be used to claim a drop
    "ClaimDrop": GQLOperation(
        "DropsPage_ClaimDropRewards",
        "a455deea71bdc9015b78eb49f4acfbce8baa7ccbedd28e549bb025bd0f751930",
        variables={
            "input": {
                "dropInstanceID": ...,  # drop claim_id
            },
        },
    ),
    # returns current state of points (balance, claim available) for a particular channel
    "ChannelPointsContext": GQLOperation(
        "ChannelPointsContext",
        "374314de591e69925fce3ddc2bcf085796f56ebb8cad67a0daa3165c03adc345",
        variables={
            "channelLogin": ...,  # channel login
        },
    ),
    # read only: the logins the account follows, oldest follow first, 100 per page; the answer is
    # data.user.follows.{edges[].node.login, edges[].cursor, pageInfo.hasNextPage}
    "ChannelFollows": GQLOperation(
        "ChannelFollows",
        "eecf815273d3d949e5cf0085cc5084cd8a1b5b7b6f7990cf43cb0beadf546907",
        variables={
            "limit": 100,
            "order": "ASC",
            "cursor": "",  # the last edge's cursor of the previous page
        },
    ),
    # returns all in-progress campaigns
    "Inventory": GQLOperation(
        "Inventory",
        "d86775d0ef16a63a33ad52e80eaff963b2d5b72fada7c991504a57496e1d8e4b",
        variables={
            "fetchRewardCampaigns": False,
        },
    ),
    # returns current state of drops (current drop progress)
    "CurrentDrop": GQLOperation(
        "DropCurrentSessionContext",
        "4d06b702d25d652afb9ef835d2a550031f1cf762b193523a92166f40ea3d142b",
        variables={
            "channelID": ...,  # watched channel ID as a str
            "channelLogin": "",  # always empty string
        },
    ),
    # returns all available campaigns
    "Campaigns": GQLOperation(
        "ViewerDropsDashboard",
        "5a4da2ab3d5b47c9f9ce864e727b2cb346af1e3ea8b897fe8f704a97ff017619",
        variables={
            "fetchRewardCampaigns": False,
        },
    ),
    # returns extended information about a particular campaign
    "CampaignDetails": GQLOperation(
        "DropCampaignDetails",
        "039277bf98f3130929262cc7c6efd9c141ca3749cb6dca442fc8ead9a53f77c1",
        variables={
            "channelLogin": ...,  # user login
            "dropID": ...,  # campaign ID
        },
    ),
    # returns drops available for a particular channel
    "AvailableDrops": GQLOperation(
        "DropsHighlightService_AvailableDrops",
        "9a62a09bce5b53e26e64a671e530bc599cb6aab1e5ba3cbd5d85966d3940716f",
        variables={
            "channelID": ...,  # channel ID as a str
        },
    ),
    # retuns stream playback access token
    "PlaybackAccessToken": GQLOperation(
        "PlaybackAccessToken",
        "ed230aa1e33e07eebb8928504583da78a5173989fadfb1ac94be06a04f3cdbe9",
        variables={
            "isLive": True,
            "isVod": False,
            "login": ...,  # channel login
            "platform": "web",
            "playerType": "site",
            "vodID": "",
        },
    ),
    # returns live channels for a particular game
    "GameDirectory": GQLOperation(
        "DirectoryPage_Game",
        "cb5dc816e139dcb8a118f14b4b677d59abc224a4b016c4bc2bb00a47fe0ddec4",
        variables={
            "limit": 30,  # limit of channels returned
            "slug": ...,  # game slug
            "imageWidth": 50,
            "includeCostreaming": False,
            "options": {
                "broadcasterLanguages": [],
                "freeformTags": None,
                "includeRestricted": ["SUB_ONLY_LIVE"],
                "recommendationsContext": {"platform": "web"},
                "sort": "RELEVANCE",  # also accepted: "VIEWER_COUNT"
                "systemFilters": [],
                "tags": [],
                "requestID": "JIRA-VXP-2397",
            },
            "sortTypeIsRecency": False,
        },
    ),
    "SlugRedirect": GQLOperation(  # can be used to turn game name -> game slug
        "DirectoryGameRedirect",
        "1f0300090caceec51f33c5e20647aceff9017f740f223c3c532ba6fa59f6b6cc",
        variables={
            "name": ...,  # game name
        },
    ),
    "NotificationsView": GQLOperation(  # unused, triggers notifications "update-summary"
        "OnsiteNotifications_View",
        "e8e06193f8df73d04a1260df318585d1bd7a7bb447afa058e52095513f2bfa4f",
        variables={
            "input": {},
        },
    ),
    "NotificationsList": GQLOperation(  # unused
        "OnsiteNotifications_ListNotifications",
        "11cdb54a2706c2c0b2969769907675680f02a6e77d8afe79a749180ad16bfea6",
        variables={
            "cursor": "",
            "displayType": "VIEWER",
            "language": "en",
            "limit": 10,
            "shouldLoadLastBroadcast": False,
        },
    ),
    "NotificationsDelete": GQLOperation(
        "OnsiteNotifications_DeleteNotification",
        "13d463c831f28ffe17dccf55b3148ed8b3edbbd0ebadd56352f1ff0160616816",
        variables={
            "input": {
                "id": "",  # ID of the notification to delete
            }
        },
    ),
}
