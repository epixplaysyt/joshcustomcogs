from .orbitlink import OrbitLink

async def setup(bot):
    await bot.add_cog(OrbitLink(bot))
